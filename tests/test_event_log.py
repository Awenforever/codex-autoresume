"""Guard event log: 7-day retention, bilingual rows, quota/reset events."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta

from codex_autoresume.daemon import Daemon
from codex_autoresume.ratelimits import QuotaSnapshot, Window
from codex_autoresume.state import WatcherState, load_state, save_state


def _daemon(state_path=None):
    d = object.__new__(Daemon)
    d.state = WatcherState(state_path=state_path or os.path.join(
        tempfile.mkdtemp(prefix="cxr-ev-"), "state.json"))
    d._snapshot = None
    d._state_mtime = 0.0
    return d


class TestEventLog(unittest.TestCase):
    def test_append_is_bilingual_and_persisted(self):
        d = _daemon()
        d._log_event("credit_consumed", "已消耗 1 张", "Spent one", "abcdefgh-x")
        st = load_state(d.state.state_path)
        self.assertEqual(len(st.event_log), 1)
        e = st.event_log[0]
        self.assertEqual(e["kind"], "credit_consumed")
        self.assertEqual((e["zh"], e["en"]), ("已消耗 1 张", "Spent one"))
        self.assertEqual(e["thread"], "abcdefgh")

    def test_older_than_seven_days_is_pruned(self):
        d = _daemon()
        old = (datetime.now().astimezone() - timedelta(days=8)).isoformat(
            timespec="seconds")
        d.state.event_log = [{"at": old, "kind": "x", "zh": "旧", "en": "old"}]
        save_state(d.state)
        d._log_event("reset_weekly", "周窗口已重置", "Weekly window reset")
        st = load_state(d.state.state_path)
        kinds = [e["kind"] for e in st.event_log]
        self.assertEqual(kinds, ["reset_weekly"])

    def test_capped_at_400(self):
        d = _daemon()
        d.state.event_log = [
            {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
             "kind": "x", "zh": "x", "en": "x"} for _ in range(400)]
        save_state(d.state)
        d._log_event("y", "y", "y")
        st = load_state(d.state.state_path)
        self.assertEqual(len(st.event_log), 400)
        self.assertEqual(st.event_log[-1]["kind"], "y")


class TestQuotaEvents(unittest.TestCase):
    def test_exhaustion_and_reset_are_logged(self):
        d = _daemon()
        d.state.prev_primary_pct = 99
        d.state.prev_secondary_pct = 99
        d._snapshot = QuotaSnapshot(primary=Window(used_percent=100),
                                    secondary=Window(used_percent=100))
        d._record_reset_events()
        kinds = [e["kind"] for e in d.state.event_log]
        self.assertIn("exhausted_primary", kinds)
        self.assertIn("exhausted_weekly", kinds)
        # window rolls: 5h 100 -> 0, weekly 100 -> 0
        d._snapshot = QuotaSnapshot(primary=Window(used_percent=0),
                                    secondary=Window(used_percent=0))
        d._record_reset_events()
        kinds = [e["kind"] for e in d.state.event_log]
        self.assertIn("reset_primary", kinds)
        self.assertIn("reset_weekly", kinds)

class TestSeedBackfill(unittest.TestCase):
    def test_backfill_from_existing_state_once(self):
        d = _daemon()
        d.state.credit_events = [{"landed_at": "2026-11-26T16:30:53+08:00",
                                  "expires_at": 1798260490}]
        d.state.reset_events = [{"kind": "weekly",
                                 "at": "2026-11-27T11:41:43+08:00"}]
        d.state.secondary_exhausted_at = "2026-11-27T11:40:00+08:00"
        d._seed_event_log()
        kinds = [e["kind"] for e in d.state.event_log]
        self.assertEqual(kinds, ["credit_granted", "exhausted_weekly",
                                 "reset_weekly"])
        d._seed_event_log()
        self.assertEqual(len(d.state.event_log), 3)
