"""Resume budget: app-held attempts must not burn the daily allowance."""

import copy
import os
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from unittest import mock

import codex_autoresume.codexenv as codexenv
import codex_autoresume.daemon as dm_mod
from codex_autoresume.config import DEFAULTS
from codex_autoresume.daemon import Daemon, _today
from codex_autoresume.state import WatcherState, save_state

TID = "01a05ddb-0483-7ea1-bf01-b298b386bff8"


def _daemon():
    d = object.__new__(Daemon)
    d.cfg = copy.deepcopy(DEFAULTS)
    d.state = WatcherState(state_path=os.path.join(
        tempfile.mkdtemp(prefix="cxr-budget-"), "state.json"))
    d.codex_home = tempfile.mkdtemp(prefix="cxr-budget-home-")
    d._inflight = set()
    d._inflight_lock = threading.Lock()
    d._snapshot = None
    d._state_mtime = 0.0
    d._capture_resume_floor = lambda *a, **k: None
    return d


class TestRefund(unittest.TestCase):
    def test_refund_decrements_thread_and_global(self):
        d = _daemon()
        t = d.state.thread(TID)
        t.resume_count_today = 3
        t.total_resumes = 5
        d.state.global_resume_count_today = 4
        d.state.global_resume_day = _today()
        d._refund_resume_budget(t)
        self.assertEqual(t.resume_count_today, 2)
        self.assertEqual(t.total_resumes, 4)
        self.assertEqual(d.state.global_resume_count_today, 3)

    def test_refund_never_goes_negative(self):
        d = _daemon()
        t = d.state.thread(TID)
        d._refund_resume_budget(t)
        self.assertEqual(t.resume_count_today, 0)
        self.assertEqual(d.state.global_resume_count_today, 0)


class TestRepair(unittest.TestCase):
    def test_cap_burned_by_writer_busy_is_refunded(self):
        d = _daemon()
        t = d.state.thread(TID)
        t.resume_count_today = 12
        t.resume_count_day = _today()
        t.last_outcome = "writer_busy"
        d.state.global_resume_count_today = 20
        d.state.global_resume_day = _today()
        d._repair_resume_budget()
        self.assertEqual(t.resume_count_today, 0)
        self.assertEqual(d.state.global_resume_count_today, 8)
        self.assertIsNone(t.next_wake_iso)

    def test_real_resumes_are_not_refunded(self):
        d = _daemon()
        t = d.state.thread(TID)
        t.resume_count_today = 12
        t.resume_count_day = _today()
        t.last_outcome = "goal_continue"
        d._repair_resume_budget()
        self.assertEqual(t.resume_count_today, 12)


class _FakeCodex:
    def __init__(self, *a, **k):
        pass

    def goals(self):
        return [{"thread_id": TID, "status": "usage_limited"}]

    def busy_threads(self):
        return set()

    def stopped_turns(self):
        class S:
            thread_id = TID
            turn_id = "turn-1"
        return [S()]


class TestUiaTimeout(unittest.TestCase):
    def test_goal_click_timeout_returns_false_without_raising(self):
        import codex_autoresume.uia as uia
        d = _daemon()
        t = d.state.thread(TID)
        t.tracked = True
        t.is_goal = True
        with mock.patch.object(codexenv, "CodexState", _FakeCodex), \
                mock.patch.object(uia, "click_continue",
                                  side_effect=subprocess.TimeoutExpired("ps", 90)):
            self.assertFalse(d._uia_goal_continue(TID, t))

    def test_turn_click_timeout_returns_false_without_raising(self):
        import codex_autoresume.uia as uia
        d = _daemon()
        t = d.state.thread(TID)
        t.tracked = True
        t.is_goal = False
        with mock.patch.object(codexenv, "CodexState", _FakeCodex), \
                mock.patch.object(uia, "click_continue",
                                  side_effect=subprocess.TimeoutExpired("ps", 90)):
            self.assertFalse(d._uia_turn_continue(TID, "turn-1", t))


class TestWiring(unittest.TestCase):
    def test_writer_busy_paths_refund_and_startup_repairs(self):
        import codex_autoresume.daemon as dm
        src = open(dm.__file__, encoding="utf-8").read()
        self.assertEqual(src.count("self._refund_resume_budget(t)"), 2)
        self.assertIn("self._repair_resume_budget()", src)
        self.assertIn("uia goal Continue timed out", src)
        self.assertIn("uia Continue (turn) timed out", src)

class TestUiaAmbiguity(unittest.TestCase):
    """An UNGUARDED limited goal must not block the guarded one's UIA."""

    def test_unguarded_limited_goal_is_ignored(self):
        import codex_autoresume.uia as uia

        class TwoGoals(_FakeCodex):
            def goals(self):
                return [
                    {"thread_id": TID, "status": "usage_limited"},
                    {"thread_id": "other-unguarded", "status": "usage_limited"},
                ]

        d = _daemon()
        t = d.state.thread(TID)
        t.tracked = True
        t.manual = True
        t.is_goal = True
        other = d.state.thread("other-unguarded")
        other.tracked = False
        other.manual = False
        with mock.patch.object(codexenv, "CodexState", TwoGoals), \
                mock.patch.object(dm_mod, "CodexState", TwoGoals), \
                mock.patch.object(uia, "click_continue",
                                  return_value={"clicked": False,
                                                "detail": "x"}) as click:
            self.assertFalse(d._uia_goal_continue(TID, t))
            self.assertEqual(click.call_count, 1)

    def test_two_guarded_limited_goals_still_ambiguous(self):
        import codex_autoresume.uia as uia

        class TwoGuarded(_FakeCodex):
            def goals(self):
                return [
                    {"thread_id": TID, "status": "usage_limited"},
                    {"thread_id": "other-guarded", "status": "usage_limited"},
                ]

        d = _daemon()
        for tid in (TID, "other-guarded"):
            t = d.state.thread(tid)
            t.tracked = True
            t.manual = True
            t.is_goal = True
        t = d.state.thread(TID)
        with mock.patch.object(codexenv, "CodexState", TwoGuarded), \
                mock.patch.object(dm_mod, "CodexState", TwoGuarded), \
                mock.patch.object(uia, "click_continue",
                                  return_value={"clicked": True,
                                                "detail": "x"}) as click:
            self.assertFalse(d._uia_goal_continue(TID, t))
            self.assertEqual(click.call_count, 0)


class TestCodexViewCache(unittest.TestCase):
    def test_second_call_uses_cache(self):
        d = _daemon()
        calls = []

        class C:
            def __init__(self, *a, **k):
                calls.append(1)

            def list_threads(self, limit=25):
                return []

            def goals(self):
                return []

            def busy_threads(self):
                return set()

        with mock.patch.object(codexenv, "CodexState", C):
            d.codex_view()
            n = len(calls)
            d.codex_view()
        self.assertEqual(len(calls), n)


class TestCodexViewFailure(unittest.TestCase):
    def test_failure_is_not_cached(self):
        d = _daemon()
        calls = []

        class Boom:
            def __init__(self, *a, **k):
                calls.append(1)
                raise OSError("db busy")

        with mock.patch.object(codexenv, "CodexState", Boom):
            self.assertEqual(d.codex_view()["threads"], [])
            self.assertEqual(d.codex_view()["threads"], [])
        self.assertEqual(len(calls), 2)


class TestViewSnapshot(unittest.TestCase):
    def test_cached_view_never_touches_db(self):
        import time as _t
        d = _daemon()
        view = {"threads": [], "goals": {}, "busy": set()}
        d._codex_view = (_t.monotonic(), view)

        class Boom:
            def __init__(self, *a, **k):
                raise AssertionError("db touched on request thread")

        with mock.patch.object(codexenv, "CodexState", Boom):
            self.assertIs(d.codex_view(), view)

    def test_refresh_keeps_last_good_view_on_failure(self):
        import time as _t
        d = _daemon()
        old = {"threads": ["x"], "goals": {}, "busy": set()}
        d._codex_view = (_t.monotonic(), old)
        with mock.patch.object(codexenv, "CodexState",
                               side_effect=OSError("db locked")):
            d._refresh_codex_view_once()
        self.assertIs(d.codex_view(), old)

    def test_snapshot_interval_dense_near_reset(self):
        d = _daemon()
        d.cfg["limits_probe"]["poll_sec"] = 60
        now = datetime.now().astimezone()
        d.state.limit_until_iso = (now + timedelta(seconds=120)).isoformat()
        d.state.limit_window = "primary"
        self.assertEqual(d._snapshot_interval(), 15.0)
        d.state.limit_until_iso = (now + timedelta(hours=2)).isoformat()
        self.assertEqual(d._snapshot_interval(), 60.0)


class TestAccountAwareness(unittest.TestCase):
    @staticmethod
    def _jwt(account, plan):
        import base64
        import json as _json
        claims = {"https://api.openai.com/auth": {
            "chatgpt_account_id": account, "chatgpt_plan_type": plan}}
        payload = base64.urlsafe_b64encode(
            _json.dumps(claims).encode()).decode().rstrip("=")
        return "x." + payload + ".y"

    def test_token_identity_falls_back_to_id_token(self):
        import codex_autoresume.ratelimits as rl
        auth = {"tokens": {"id_token": self._jwt("acc-123", "plus")}}
        self.assertEqual(rl._token_identity(auth), ("acc-123", "plus"))

    def test_access_token_wins_over_stale_id_token(self):
        # 2026-12-09: after switching back to personal, the access token
        # already named the personal workspace while the ID token still
        # named Business hours later; the API answers for the access token
        import codex_autoresume.ratelimits as rl
        auth = {"tokens": {
            "access_token": self._jwt("personal-acc", "plus"),
            "id_token": self._jwt("business-acc", "team")}}
        self.assertEqual(rl._token_identity(auth),
                         ("personal-acc", "plus"))

    def test_non_jwt_access_token_uses_id_token(self):
        import codex_autoresume.ratelimits as rl
        auth = {"tokens": {
            "access_token": "opaque-token",
            "id_token": self._jwt("acc-9", "team")}}
        self.assertEqual(rl._token_identity(auth), ("acc-9", "team"))

    def test_credit_skipped_for_other_account(self):
        import codex_autoresume.ratelimits as rl
        from codex_autoresume.ratelimits import QuotaSnapshot, Window

        class FakeThread:
            id = TID
            creator_account_id = "other-acc"

        d = _daemon()
        t = d.state.thread(TID)
        t.tracked = True
        t.guard_reset_card = True
        t.last_kind = "usage_weekly"
        d.codex_view = lambda: {"threads": [FakeThread()], "goals": {}, "busy": set()}
        snap = QuotaSnapshot(primary=Window(used_percent=10),
                             secondary=Window(used_percent=100),
                             reset_credits_available=2,
                             account_id="active-acc")
        with mock.patch.object(rl, "consume_reset_credit") as consume, \
                mock.patch.object(rl, "fetch_quota_http",
                                  side_effect=rl.RateLimitError("offline")):
            d._maybe_consume_reset_card(snap)
        consume.assert_not_called()
        self.assertEqual(t.resume_count_today, 0)
