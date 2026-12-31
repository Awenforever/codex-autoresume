"""Watchdog: restart the daemon through the scheduled task when it died."""

import os
import tempfile
import unittest

from codex_autoresume import watchdog


class WatchdogTest(unittest.TestCase):
    def test_panel_reachable_is_noop(self):
        started = []
        out = watchdog.check({}, tempfile.mkdtemp(), probe=lambda: True,
                             lock_alive=lambda d: False,
                             start_task=lambda n: started.append(n) or True)
        self.assertEqual(out, "ok")
        self.assertEqual(started, [])

    def test_live_lock_skips_start(self):
        started = []
        out = watchdog.check({}, tempfile.mkdtemp(), probe=lambda: False,
                             lock_alive=lambda d: True,
                             start_task=lambda n: started.append(n) or True)
        self.assertEqual(out, "alive")
        self.assertEqual(started, [])

    def test_dead_daemon_starts_task_and_logs(self):
        d = tempfile.mkdtemp(prefix="cxr-wd-")
        names = []
        out = watchdog.check({}, d, probe=lambda: False,
                             lock_alive=lambda x: False,
                             start_task=lambda n: names.append(n) or True)
        self.assertEqual(out, "started")
        self.assertEqual(names, ["codex-autoresume"])
        with open(os.path.join(d, "watchdog.log"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("daemon unreachable; start task rc=0", text)

    def test_start_failure_is_reported(self):
        d = tempfile.mkdtemp(prefix="cxr-wd-")
        out = watchdog.check({}, d, probe=lambda: False,
                             lock_alive=lambda x: False,
                             start_task=lambda n: False)
        self.assertEqual(out, "start_failed")
        with open(os.path.join(d, "watchdog.log"), encoding="utf-8") as f:
            self.assertIn("rc=failed", f.read())

    def test_lock_file_pid_check(self):
        d = tempfile.mkdtemp(prefix="cxr-wd-")
        self.assertFalse(watchdog._lock_alive(d))
        with open(os.path.join(d, "daemon.lock"), "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        self.assertTrue(watchdog._lock_alive(d))
        with open(os.path.join(d, "daemon.lock"), "w", encoding="utf-8") as f:
            f.write("99999999")
        self.assertFalse(watchdog._lock_alive(d))

    def test_update_in_progress_skips_start(self):
        d = tempfile.mkdtemp(prefix="cxr-wd-")
        with open(os.path.join(d, "update_job.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        started = []
        out = watchdog.check({}, d, probe=lambda: False,
                             lock_alive=lambda x: False,
                             start_task=lambda n: started.append(n) or True)
        self.assertEqual(out, "updating")
        self.assertEqual(started, [])

    def test_hung_daemon_restarts_after_consecutive_failures(self):
        d = tempfile.mkdtemp(prefix="cxr-wd-")
        restarts = []
        started = []
        kw = dict(probe=lambda: False, lock_alive=lambda x: True,
                  start_task=lambda n: started.append(n) or True,
                  restart_task=lambda n: restarts.append(n) or True)
        self.assertEqual(watchdog.check({}, d, **kw), "alive")
        self.assertEqual(restarts, [])
        self.assertTrue(os.path.exists(
            os.path.join(d, "watchdog_state.json")))
        self.assertEqual(watchdog.check({}, d, **kw), "restarted")
        self.assertEqual(restarts, ["codex-autoresume"])
        self.assertEqual(started, [])
        self.assertFalse(os.path.exists(
            os.path.join(d, "watchdog_state.json")))
        with open(os.path.join(d, "watchdog.log"), encoding="utf-8") as f:
            self.assertIn("panel unreachable for 2 checks", f.read())

    def test_recovered_probe_clears_hung_counter(self):
        d = tempfile.mkdtemp(prefix="cxr-wd-")
        self.assertEqual(watchdog.check(
            {}, d, probe=lambda: False, lock_alive=lambda x: True,
            start_task=lambda n: True, restart_task=lambda n: True), "alive")
        out = watchdog.check(
            {}, d, probe=lambda: True, lock_alive=lambda x: True,
            start_task=lambda n: True, restart_task=lambda n: True)
        self.assertEqual(out, "ok")
        self.assertFalse(os.path.exists(
            os.path.join(d, "watchdog_state.json")))

    def test_hung_restart_failure_is_reported(self):
        d = tempfile.mkdtemp(prefix="cxr-wd-")
        with open(os.path.join(d, "watchdog_state.json"), "w",
                  encoding="utf-8") as f:
            f.write('{"panel_fail_count": 1}')
        out = watchdog.check(
            {}, d, probe=lambda: False, lock_alive=lambda x: True,
            start_task=lambda n: True, restart_task=lambda n: False)
        self.assertEqual(out, "restart_failed")

    def test_stale_update_job_is_ignored(self):
        d = tempfile.mkdtemp(prefix="cxr-wd-")
        p = os.path.join(d, "update_job.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{}")
        os.utime(p, (0, 0))
        out = watchdog.check({}, d, probe=lambda: False,
                             lock_alive=lambda x: False,
                             start_task=lambda n: True)
        self.assertEqual(out, "started")

    def test_cli_has_watchdog_command(self):
        from codex_autoresume.cli import build_parser
        args = build_parser().parse_args(["watchdog"])
        self.assertEqual(args.cmd, "watchdog")


if __name__ == "__main__":
    unittest.main()
