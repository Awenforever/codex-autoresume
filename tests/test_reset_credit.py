"""Credit auto-redeem: opt-in semantics, idempotency and panel feedback."""

import os
import tempfile
import threading
import unittest
from unittest import mock

from codex_autoresume import ratelimits
from codex_autoresume.daemon import Daemon
from codex_autoresume.ratelimits import (QuotaSnapshot, RateLimitError, Window)
from codex_autoresume.state import WatcherState, save_state

TID = "thread-credit-0001"
WEEKLY_RESET = 1_800_000_000


def make_snapshot(secondary=100, credits=2, weekly_reset=WEEKLY_RESET):
    return QuotaSnapshot(
        primary=Window(used_percent=10),
        secondary=Window(used_percent=secondary, resets_at=weekly_reset),
        reset_credits_available=credits,
    )


def make_daemon(state):
    d = object.__new__(Daemon)
    d.state = state
    d.state_dir = os.path.dirname(state.state_path)
    d.codex_bin = "codex"
    d.codex_home = os.path.join(d.state_dir, "codex-home")
    d._snapshot = None
    d._snapshot_at = 0.0
    d._wake = threading.Event()
    d.notified = []
    d._notify = lambda tid, kind: d.notified.append((tid, kind))
    return d


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxr-credit-")
        self.state = WatcherState(
            state_path=os.path.join(self.tmp, "state.json"))
        self.daemon = make_daemon(self.state)
        self.calls = []

        def fake_consume(codex_bin, key, credit_id=None):
            self.calls.append(key)
            return {"outcome": "reset"}

        p1 = mock.patch.object(ratelimits, "consume_reset_credit",
                               side_effect=fake_consume)
        p2 = mock.patch.object(ratelimits, "fetch_quota_http",
                               side_effect=RateLimitError("offline"))
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        p1.start()
        p2.start()

    def thread(self, **kw):
        t = self.state.thread(TID)
        t.guard_reset_card = kw.get("card", True)
        t.tracked = kw.get("tracked", False)
        t.manual = kw.get("tracked", False)
        t.last_kind = kw.get("kind", "usage_weekly")
        if "reset_at" in kw:
            t.last_reset_at = kw["reset_at"]
        return t


class TestEligibility(_Base):
    def test_weekly_not_exhausted_never_spends(self):
        self.thread()
        self.daemon._maybe_consume_reset_card(make_snapshot(secondary=92))
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.state.reset_card_key)

    def test_no_opt_in_never_spends(self):
        self.thread(card=None)
        self.daemon._maybe_consume_reset_card(make_snapshot())
        self.assertEqual(self.calls, [])

    def test_guard_off_still_spends(self):
        # the switch is the opt-in; pausing auto-resume must not disarm it
        t = self.thread(tracked=False)
        self.assertFalse(t.tracked)
        self.daemon._maybe_consume_reset_card(make_snapshot())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(t.last_kind, "")
        self.assertEqual(t.next_wake_iso, None)
        self.assertIn("reset_card_consumed", [h["kind"] for h in t.history])

    def test_goal_limited_counts(self):
        self.thread(kind="goal_limited")
        self.daemon._maybe_consume_reset_card(make_snapshot())
        self.assertEqual(len(self.calls), 1)

    def test_usage_primary_with_weekly_reset_counts(self):
        from datetime import datetime, timedelta
        reset = (datetime.now().astimezone() + timedelta(days=5)
                 ).isoformat(timespec="seconds")
        self.thread(kind="usage_primary", reset_at=reset)
        self.daemon._maybe_consume_reset_card(make_snapshot())
        self.assertEqual(len(self.calls), 1)

    def test_completed_thread_does_not_count(self):
        self.thread(kind="")
        self.daemon._maybe_consume_reset_card(make_snapshot())
        self.assertEqual(self.calls, [])


class TestIdempotency(_Base):
    def test_same_key_across_retries_and_new_key_per_window(self):
        self.thread()
        keys = []

        def boom(codex_bin, key, credit_id=None):
            keys.append(key)
            raise RateLimitError("timeout")

        with mock.patch.object(ratelimits, "consume_reset_credit",
                               side_effect=boom):
            self.daemon._maybe_consume_reset_card(make_snapshot())
            self.daemon._maybe_consume_reset_card(make_snapshot())
            self.assertEqual(len(keys), 2)
            self.assertEqual(keys[0], keys[1])
            self.assertIsNotNone(self.state.reset_card_key)
            # a new weekly window is a new logical redemption
            self.daemon._maybe_consume_reset_card(
                make_snapshot(weekly_reset=WEEKLY_RESET + 604800))
            self.assertEqual(len(keys), 3)
            self.assertNotEqual(keys[2], keys[0])
        self.assertEqual(self.state.reset_card_key_window,
                         WEEKLY_RESET + 604800)

    def test_key_cleared_on_success(self):
        self.thread()
        self.daemon._maybe_consume_reset_card(make_snapshot())
        self.assertIsNone(self.state.reset_card_key)
        self.assertIsNone(self.state.reset_card_key_window)


class TestCreditStatus(_Base):
    def test_states(self):
        t = self.thread()
        self.assertEqual(self.daemon.credit_status(TID), {"state": "pending"})
        self.daemon._snapshot = make_snapshot(credits=0)
        self.assertEqual(self.daemon.credit_status(TID),
                         {"state": "no_credits"})
        self.daemon._snapshot = make_snapshot(secondary=92)
        self.assertEqual(self.daemon.credit_status(TID), {"state": "armed"})
        self.daemon._snapshot = make_snapshot()
        self.assertEqual(self.daemon.credit_status(TID),
                         {"state": "redeeming"})
        t.last_kind = ""
        self.assertEqual(self.daemon.credit_status(TID),
                         {"state": "not_waiting"})
        t.guard_reset_card = False
        self.assertEqual(self.daemon.credit_status(TID), {"state": "off"})


class TestPanelFeedback(_Base):
    def test_toggle_returns_status_and_wakes(self):
        from codex_autoresume.control import ControlApi
        self.thread(card=False, kind="usage_weekly")
        self.daemon._snapshot = make_snapshot(secondary=92)
        api = ControlApi(self.daemon)
        out = api.set_thread(TID, {"reset_card": True})
        self.assertEqual(out["credit"], {"state": "armed"})
        self.assertTrue(self.daemon._wake.is_set())
        out = api.set_thread(TID, {"reset_card": False})
        self.assertEqual(out["credit"], {"state": "off"})


if __name__ == "__main__":
    unittest.main()