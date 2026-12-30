import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

from codex_autoresume.state import (InstanceLock, ThreadState, WatcherState,
                                    load_state, save_state)


class TestState(unittest.TestCase):
    def test_roundtrip(self):
        d = tempfile.mkdtemp(prefix="cxr-state-")
        path = os.path.join(d, "state.json")
        st = WatcherState(state_path=path)
        t = st.thread("t1")
        t.tracked = True
        t.is_goal = True
        t.append_history({"at": "now", "kind": "success"})
        st.seen_sources.add("turn:x")
        st.turns_watermark = 42
        st.weekly_ratio_plan = "plus"
        st.weekly_ratio_windows = [{"b": 1000, "dp": 100, "ds": 16}]
        st.weekly_ratio_b = 4600
        st.weekly_ratio_p0 = 0
        st.weekly_ratio_s0 = 16
        st.weekly_ratio_p1 = 41
        st.weekly_ratio_s1 = 22
        save_state(st)
        st2 = load_state(path)
        self.assertTrue(st2.threads["t1"].tracked)
        self.assertTrue(st2.threads["t1"].is_goal)
        self.assertEqual(st2.threads["t1"].history[0]["kind"], "success")
        self.assertIn("turn:x", st2.seen_sources)
        self.assertEqual(st2.turns_watermark, 42)
        self.assertEqual(st2.weekly_ratio_plan, "plus")
        self.assertEqual(st2.weekly_ratio_windows,
                         [{"b": 1000, "dp": 100, "ds": 16}])
        self.assertEqual((st2.weekly_ratio_b, st2.weekly_ratio_p0,
                          st2.weekly_ratio_s0, st2.weekly_ratio_p1,
                          st2.weekly_ratio_s1), (4600, 0, 16, 41, 22))

    def test_counters(self):
        t = ThreadState(resume_count_day="2026-10-24", resume_count_today=2)
        self.assertTrue(t.bump_resume_counter("2026-10-24", cap=3))
        self.assertFalse(t.bump_resume_counter("2026-10-24", cap=3))
        self.assertTrue(t.bump_resume_counter("2026-10-25", cap=3))
        self.assertEqual(t.resume_count_today, 1)

    def test_success_counter_migrates_from_history(self):
        d = tempfile.mkdtemp(prefix="cxr-succ-")
        path = os.path.join(d, "state.json")
        st = WatcherState(state_path=path)
        t = st.thread("t1")
        t.total_resumes = 3
        t.append_history({"at": "a", "ok": True})
        t.append_history({"at": "b", "ok": False})
        t.append_history({"at": "c", "ok": True})
        save_state(st)
        st2 = load_state(path)
        # attempts preserved; successes derived from history on old state
        self.assertEqual(st2.threads["t1"].total_resumes, 3)
        self.assertEqual(st2.threads["t1"].success_resumes, 2)

    def test_stats_reset_survives_reload(self):
        d = tempfile.mkdtemp(prefix="cxr-zsucc-")
        path = os.path.join(d, "state.json")
        st = WatcherState(state_path=path)
        t = st.thread("t1")
        t.append_history({"at": "a", "ok": True})
        t.append_history({"at": "b", "ok": True})
        st.stats_reset_at = "2026-10-28T00:00:00+00:00"
        save_state(st)
        st2 = load_state(path)
        # an operator zeroed the counters: history must not resurrect them
        self.assertEqual(st2.threads["t1"].success_resumes, 0)
        self.assertEqual(st2.stats_reset_at, "2026-10-28T00:00:00+00:00")

    def test_history_cap(self):
        t = ThreadState()
        for i in range(60):
            t.append_history({"i": i})
        self.assertEqual(len(t.history), 50)
        self.assertEqual(t.history[-1]["i"], 59)

    def test_lock(self):
        d = tempfile.mkdtemp(prefix="cxr-lock-")
        lock = InstanceLock(os.path.join(d, "daemon.lock"))
        self.assertTrue(lock.acquire())
        lock2 = InstanceLock(os.path.join(d, "daemon.lock"))
        self.assertFalse(lock2.acquire())
        lock.release()
        self.assertTrue(lock2.acquire())
        lock2.release()

    def test_lock_stale_pid_reaped(self):
        d = tempfile.mkdtemp(prefix="cxr-lock-")
        p = os.path.join(d, "daemon.lock")
        os.makedirs(d, exist_ok=True)
        with open(p, "w") as f:
            f.write("99999999")          # definitely dead pid
        os.utime(p, (0, 0))              # ancient mtime
        lock = InstanceLock(p)
        self.assertTrue(lock.acquire())
        lock.release()


class StateDurabilityTest(unittest.TestCase):
    def _new(self, prefix):
        d = tempfile.mkdtemp(prefix=prefix)
        return d, os.path.join(d, "state.json")

    def test_save_fsyncs_and_rotates_backup(self):
        d, path = self._new("cxr-durable-")
        st = WatcherState(state_path=path)
        st.paused = False
        save_state(st)
        self.assertTrue(os.path.exists(path))
        self.assertFalse(os.path.exists(path + ".bak"))
        st.paused = True
        with mock.patch("codex_autoresume.state.os.fsync") as fs:
            save_state(st)
        self.assertGreaterEqual(fs.call_count, 1)
        self.assertTrue(os.path.exists(path + ".bak"))
        self.assertFalse(load_state(path + ".bak").paused)
        self.assertTrue(load_state(path).paused)
        self.assertFalse(os.path.exists(path + ".tmp"))

    def test_corrupt_primary_falls_back_to_backup(self):
        d, path = self._new("cxr-fallback-")
        st = WatcherState(state_path=path)
        st.turns_watermark = 11
        save_state(st)
        st.turns_watermark = 22
        save_state(st)                      # primary=22, bak=11
        with open(path, "wb") as f:
            f.write(b"\x00" * 4096)
        got = load_state(path)
        self.assertEqual(got.turns_watermark, 11)
        self.assertEqual(got.state_path, path)
        names = os.listdir(d)
        self.assertTrue(any(n.startswith("state.json.corrupt-")
                            for n in names), names)
        self.assertTrue(os.path.exists(path + ".bak"))

    def test_missing_primary_recovers_from_backup(self):
        d, path = self._new("cxr-missing-")
        st = WatcherState(state_path=path)
        st.turns_watermark = 5
        save_state(st)
        save_state(st)
        os.remove(path)
        self.assertEqual(load_state(path).turns_watermark, 5)

    def test_both_corrupt_starts_empty_and_quarantines(self):
        d, path = self._new("cxr-bothbad-")
        with open(path, "wb") as f:
            f.write(b"\x00" * 128)
        with open(path + ".bak", "w", encoding="utf-8") as f:
            f.write("{not json")
        got = load_state(path)
        self.assertEqual(got.threads, {})
        names = os.listdir(d)
        corrupt = [n for n in names if ".corrupt-" in n]
        self.assertEqual(len(corrupt), 2, names)

    def test_corrupt_primary_never_overwrites_good_backup_on_save(self):
        d, path = self._new("cxr-keepbak-")
        st = WatcherState(state_path=path)
        st.turns_watermark = 7
        save_state(st)
        save_state(st)                      # bak=7, primary=7
        with open(path, "wb") as f:
            f.write(b"\x00" * 64)
        st.turns_watermark = 9
        save_state(st)
        self.assertEqual(load_state(path + ".bak").turns_watermark, 7)
        self.assertEqual(load_state(path).turns_watermark, 9)

    def test_daily_snapshot_is_kept_and_pruned(self):
        d, path = self._new("cxr-snap-")
        st = WatcherState(state_path=path)
        st.turns_watermark = 31
        save_state(st)
        snap_dir = os.path.join(d, "snapshots")
        today = os.path.join(snap_dir, "state-%s.json" % time.strftime("%Y%m%d"))
        self.assertTrue(os.path.exists(today))
        self.assertEqual(load_state(today).turns_watermark, 31)
        os.makedirs(snap_dir, exist_ok=True)
        for i in range(1, 21):
            with open(os.path.join(snap_dir, "state-202001%02d.json" % i),
                      "w", encoding="utf-8") as f:
                f.write("{}")
        with mock.patch("codex_autoresume.state.time.strftime",
                        return_value="20261231"):
            save_state(st)
        names = sorted(n for n in os.listdir(snap_dir)
                       if n.startswith("state-") and n.endswith(".json"))
        self.assertEqual(len(names), 14, names)
        self.assertIn("state-20261231.json", names)
        self.assertIn("state-20200120.json", names)
        self.assertNotIn("state-20200101.json", names)

    def test_news_source_health_roundtrips(self):
        d, path = self._new("cxr-health-")
        st = WatcherState(state_path=path)
        st.news_source_health = {
            "codex-reset": {"ok": True, "error": ""},
            "willreset": {"ok": False, "error": "HTTP Error 502"},
        }
        save_state(st)
        got = load_state(path).news_source_health
        self.assertEqual(got["codex-reset"], {"ok": True, "error": ""})
        self.assertEqual(got["willreset"]["error"], "HTTP Error 502")


class DaemonRunGuardTest(unittest.TestCase):
    def test_load_state_failure_does_not_mask_or_save_none(self):
        from concurrent.futures import ThreadPoolExecutor
        from codex_autoresume import daemon as dmod
        root = tempfile.mkdtemp(prefix="cxr-runguard-")
        d = dmod.Daemon.__new__(dmod.Daemon)
        d.cfg = {"control_api": {"enabled": False}}
        d.state_dir = root
        d.state_path = os.path.join(root, "state.json")
        d.lock_path = os.path.join(root, "daemon.lock")
        d.log_path = os.path.join(root, "daemon.log")
        d.state = None
        d.codex_bin = "codex"
        d.codex_home = root
        d._resume_pool = ThreadPoolExecutor(1)
        with mock.patch.object(dmod, "load_state",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(dmod, "save_state") as sv:
            with self.assertRaises(RuntimeError):
                d.run(once=True)
        self.assertFalse(sv.called)


if __name__ == "__main__":
    unittest.main()
