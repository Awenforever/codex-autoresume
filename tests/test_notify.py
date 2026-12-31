"""Desktop notification helper: quoting and PowerShell command shape."""

import unittest
from unittest import mock

from codex_autoresume import notify


class NotifyTest(unittest.TestCase):
    def test_ps_quote_escapes_single_quotes(self):
        self.assertEqual(notify._psq("a'b"), "'a''b'")

    def test_desktop_spawns_powershell_with_balloon(self):
        with mock.patch.object(notify.os, "name", "nt"), \
                mock.patch.object(notify.subprocess, "Popen") as popen:
            self.assertTrue(notify.desktop("Codex Guard", "资讯源降级"))
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[0], "powershell")
        script = cmd[-1]
        self.assertIn("ShowBalloonTip", script)
        self.assertIn("'Codex Guard'", script)
        self.assertIn("'资讯源降级'", script)

    def test_desktop_noop_on_posix(self):
        with mock.patch.object(notify.os, "name", "posix"), \
                mock.patch.object(notify.subprocess, "Popen") as popen:
            self.assertFalse(notify.desktop("t", "m"))
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
