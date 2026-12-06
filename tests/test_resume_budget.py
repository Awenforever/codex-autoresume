"""Resume budget: app-held attempts must not burn the daily allowance."""

import copy
import os
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime
from unittest import mock

import codex_autoresume.codexenv as codexenv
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