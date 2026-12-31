"""Event-driven auth.json watcher and daemon wake-up flag."""

import os
import struct
import tempfile
import threading
import time
import unittest

from codex_autoresume import authwatch


class AuthWatchTest(unittest.TestCase):
    def test_notify_names_parses_utf16_entries(self):
        def entry(name, next_off=0):
            b = name.encode("utf-16-le")
            return struct.pack("<III", next_off, 0x10, len(b)) + b
        e1 = entry("state.sqlite")
        raw = entry("state.sqlite", len(e1)) + entry("auth.json")
        self.assertEqual(list(authwatch.notify_names(raw)),
                         ["state.sqlite", "auth.json"])

    def test_signature_changes_after_write(self):
        d = tempfile.mkdtemp(prefix="cxr-authsig-")
        p = os.path.join(d, "auth.json")
        self.assertIsNone(authwatch.signature(p))
        with open(p, "w", encoding="utf-8") as f:
            f.write("a")
        s1 = authwatch.signature(p)
        self.assertIsNotNone(s1)
        with open(p, "a", encoding="utf-8") as f:
            f.write("b")
        self.assertNotEqual(authwatch.signature(p), s1)

    def test_poll_watcher_fires_on_change(self):
        d = tempfile.mkdtemp(prefix="cxr-authwatch-")
        p = os.path.join(d, "auth.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("a")
        fired = threading.Event()
        watcher = authwatch.AuthWatcher(p, fired.set, interval=0.02)
        watcher.start()
        try:
            time.sleep(0.05)
            with open(p, "a", encoding="utf-8") as f:
                f.write("b")
            self.assertTrue(fired.wait(2.0))
        finally:
            watcher.stop()

    def test_daemon_auth_change_pending_forces_snapshot_once(self):
        from codex_autoresume.daemon import Daemon
        d = object.__new__(Daemon)
        root = tempfile.mkdtemp(prefix="cxr-authwake-")
        d.codex_home = root
        d._auth_changed = threading.Event()
        d._wake = threading.Event()
        p = os.path.join(root, "auth.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("a")
        d._auth_sig = authwatch.signature(p)
        d._snapshot_at = 123.0
        with open(p, "a", encoding="utf-8") as f:
            f.write("b")
        self.assertTrue(d._auth_change_pending())
        self.assertEqual(d._snapshot_at, 0.0)
        self.assertFalse(d._auth_change_pending())
        d._on_auth_changed()
        self.assertTrue(d._auth_changed.is_set())
        self.assertTrue(d._wake.is_set())
        self.assertTrue(d._auth_change_pending())


if __name__ == "__main__":
    unittest.main()
