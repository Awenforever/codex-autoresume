"""Windows runner: register a logon task without schtasks' 72h default cap."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codex_autoresume import installer


def _cp(stdout="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, "")


class TaskLimitTest(unittest.TestCase):
    def test_clears_or_reports_unlimited(self):
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("OK\n")):
            self.assertIs(installer._ensure_task_unlimited_nt(), True)

    def test_reports_previous_cap_when_fixed(self):
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("FIXED: was PT72H\n")):
            state, detail = installer._ensure_task_unlimited_nt_detail()
        self.assertIs(state, True)
        self.assertEqual(detail, "was PT72H")

    def test_absent_task(self):
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("ABSENT\n")):
            self.assertIsNone(installer._ensure_task_unlimited_nt())

    def test_failure_token(self):
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("FAIL:PT72H\n")):
            self.assertIs(installer._ensure_task_unlimited_nt(), False)

    def test_failure_keeps_the_error_detail(self):
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("FAIL: Access is denied.\n")):
            state, detail = installer._ensure_task_unlimited_nt_detail()
        self.assertIs(state, False)
        self.assertIn("Access is denied", detail)

    def test_powershell_error(self):
        with mock.patch.object(installer, "_powershell",
                               side_effect=OSError("no powershell")):
            self.assertIs(installer._ensure_task_unlimited_nt(), False)

    def test_powershell_error_keeps_detail(self):
        with mock.patch.object(installer, "_powershell",
                               side_effect=OSError("no powershell")):
            state, detail = installer._ensure_task_unlimited_nt_detail()
        self.assertIs(state, False)
        self.assertIn("no powershell", detail)

    def test_read_limit(self):
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("PT72H\n")):
            self.assertEqual(installer._task_time_limit_nt(), "PT72H")

    def test_read_absent(self):
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("ABSENT\n")):
            self.assertIsNone(installer._task_time_limit_nt())

    def test_script_zeroes_the_cap(self):
        script = installer._TASK_LIMIT_PS % ((installer.TASK_NAME,) * 3)
        self.assertIn("ExecutionTimeLimit", script)
        self.assertIn("PT0S", script)
        self.assertIn(installer.TASK_NAME, script)


class RegisterTaskTest(unittest.TestCase):
    def _register(self, ps_result=None, ps_error=None):
        ps = mock.Mock(return_value=ps_result, side_effect=ps_error)
        with mock.patch.object(installer, "_powershell", ps):
            result = installer._register_task_unlimited_nt(
                "pythonw.exe", Path("C:/state/daemon_launcher.py"))
        return result, ps

    def test_ok(self):
        (ok, detail), ps = self._register(_cp("OK\n"))
        self.assertIs(ok, True)
        self.assertEqual(detail, "")
        script = ps.call_args.args[0]
        self.assertIn("Register-ScheduledTask", script)
        self.assertIn("-ExecutionTimeLimit ([TimeSpan]::Zero)", script)
        self.assertIn(installer.TASK_NAME, script)

    def test_failure_surfaces_the_error(self):
        (ok, detail), _ = self._register(_cp("FAIL: Access is denied.\n"))
        self.assertIs(ok, False)
        self.assertIn("Access is denied", detail)

    def test_missing_output_is_not_success(self):
        (ok, detail), _ = self._register(_cp(""))
        self.assertIs(ok, False)
        self.assertIn("no output", detail)

    def test_powershell_error(self):
        (ok, detail), _ = self._register(ps_error=OSError("no powershell"))
        self.assertIs(ok, False)
        self.assertIn("no powershell", detail)


class WatchdogTaskTest(unittest.TestCase):
    def test_script_registers_repeating_watchdog_task(self):
        script = installer._WATCHDOG_TASK_PS % (
            "'pythonw.exe'", "'\"C:/state/watchdog_launcher.py\"'",
            installer.WATCHDOG_TASK_NAME, installer.WATCHDOG_TASK_NAME)
        self.assertIn("Register-ScheduledTask", script)
        self.assertIn("-RepetitionInterval (New-TimeSpan -Minutes 2)", script)
        self.assertIn("-AtLogOn", script)
        self.assertIn(installer.WATCHDOG_TASK_NAME, script)

    def test_register_ok_and_failure(self):
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("OK\n")):
            self.assertEqual(installer._register_watchdog_nt(
                "pythonw.exe", Path("C:/state/watchdog_launcher.py")),
                (True, ""))
        with mock.patch.object(installer, "_powershell",
                               return_value=_cp("FAIL: denied\n")):
            ok, detail = installer._register_watchdog_nt(
                "pythonw.exe", Path("C:/state/watchdog_launcher.py"))
        self.assertIs(ok, False)
        self.assertIn("denied", detail)

    def test_ensure_registers_only_when_absent_on_canonical(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch("codex_autoresume.installer.os.name", "nt"), \
                mock.patch("codex_autoresume.config.default_state_dir",
                           return_value=d), \
                mock.patch.object(installer, "_powershell",
                                  return_value=_cp("ABSENT\n")), \
                mock.patch.object(installer, "_pythonw",
                                  return_value="pythonw.exe"), \
                mock.patch.object(
                    installer, "_write_watchdog_launcher",
                    return_value=d + "/watchdog_launcher.py"), \
                mock.patch.object(installer, "_register_watchdog_nt",
                                  return_value=(True, "")) as reg:
            state, detail = installer.ensure_watchdog_task_detail(d)
        self.assertIs(state, True)
        self.assertEqual(detail, "registered")
        reg.assert_called_once()

    def test_ensure_existing_task_is_noop(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch("codex_autoresume.installer.os.name", "nt"), \
                mock.patch("codex_autoresume.config.default_state_dir",
                           return_value=d), \
                mock.patch.object(
                    installer, "_powershell",
                    return_value=_cp(installer.WATCHDOG_TASK_NAME + "\n")), \
                mock.patch.object(installer, "_register_watchdog_nt") as reg:
            state, detail = installer.ensure_watchdog_task_detail(d)
        self.assertIs(state, True)
        self.assertEqual(detail, "")
        reg.assert_not_called()

    def test_ensure_skips_sandbox_instance(self):
        with tempfile.TemporaryDirectory() as d, \
                tempfile.TemporaryDirectory() as other, \
                mock.patch("codex_autoresume.installer.os.name", "nt"), \
                mock.patch("codex_autoresume.config.default_state_dir",
                           return_value=other), \
                mock.patch.object(installer, "_powershell") as ps:
            state, detail = installer.ensure_watchdog_task_detail(d)
        self.assertIsNone(state)
        self.assertEqual(detail, "not the canonical instance")
        ps.assert_not_called()


class RepairGateTest(unittest.TestCase):
    def test_canonical_instance_repairs(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch("codex_autoresume.config.default_state_dir",
                           return_value=d), \
                mock.patch.object(installer, "_ensure_task_unlimited_nt_detail",
                                  return_value=(True, "")) as ensure:
            self.assertIs(installer.repair_runner_limit(d), True)
            ensure.assert_called_once_with()

    def test_canonical_instance_reports_the_failure_reason(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch("codex_autoresume.config.default_state_dir",
                           return_value=d), \
                mock.patch.object(installer, "_ensure_task_unlimited_nt_detail",
                                  return_value=(False, "FAIL: denied")):
            self.assertEqual(installer.repair_runner_limit_detail(d),
                             (False, "FAIL: denied"))

    def test_sandbox_instance_does_not_touch_the_task(self):
        with tempfile.TemporaryDirectory() as d, \
                tempfile.TemporaryDirectory() as other, \
                mock.patch("codex_autoresume.config.default_state_dir",
                           return_value=other), \
                mock.patch.object(installer,
                                  "_ensure_task_unlimited_nt_detail") as ensure:
            self.assertIsNone(installer.repair_runner_limit(d))
            ensure.assert_not_called()


class WindowsInstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sd = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _install(self, register=(False, "FAIL: Access is denied."),
                 create_rc=0, uncap=True, shortcut=True):
        calls = []

        def fake_run(argv, *a, **kw):
            calls.append(list(argv))
            if list(argv[:2]) == ["schtasks", "/Create"]:
                return _cp(returncode=create_rc)
            return _cp()

        with mock.patch.object(
                installer, "_write_launcher",
                return_value=Path(self.sd) / "daemon_launcher.py"), \
                mock.patch.object(installer, "_pythonw",
                                  return_value="pythonw.exe"), \
                mock.patch.object(installer, "_start_detached") as detached, \
                mock.patch.object(installer, "_create_startup_shortcut",
                                  return_value=shortcut) as lnk, \
                mock.patch.object(installer, "_remove_startup_shortcut") as rm, \
                mock.patch.object(installer, "_register_task_unlimited_nt",
                                  return_value=register) as reg, \
                mock.patch.object(installer, "ensure_task_unlimited",
                                  return_value=uncap) as ensure, \
                mock.patch.object(
                    installer, "_write_watchdog_launcher",
                    return_value=Path(self.sd) / "watchdog_launcher.py"), \
                mock.patch.object(installer, "_register_watchdog_nt",
                                  return_value=(True, "")) as wreg, \
                mock.patch("codex_autoresume.installer.subprocess.run",
                           side_effect=fake_run):
            msg = installer._install_windows(self.sd)
        return msg, calls, detached, lnk, rm, reg, ensure

    def test_prefers_unlimited_registration(self):
        msg, calls, detached, lnk, rm, reg, ensure = self._install(
            register=(True, ""))
        self.assertIn("no execution limit", msg)
        self.assertIn("watchdog task", msg)
        self.assertIn(["schtasks", "/Run", "/TN", installer.TASK_NAME], calls)
        self.assertFalse([c for c in calls if c[:2] == ["schtasks", "/Create"]])
        detached.assert_not_called()
        lnk.assert_not_called()
        rm.assert_called_once_with()
        reg.assert_called_once()
        ensure.assert_not_called()

    def test_legacy_success_clears_cap_before_start(self):
        msg, calls, detached, lnk, rm, _, _ = self._install()
        self.assertIn("72h execution cap cleared", msg)
        self.assertIn(["schtasks", "/Run", "/TN", installer.TASK_NAME], calls)
        self.assertNotIn(["schtasks", "/Delete", "/TN", installer.TASK_NAME,
                          "/F"], calls)
        detached.assert_not_called()
        lnk.assert_not_called()
        rm.assert_not_called()

    def test_uncappable_task_falls_back_to_startup_shortcut(self):
        msg, calls, detached, lnk, _, _, _ = self._install(uncap=False)
        self.assertIn("Startup shortcut", msg)
        self.assertIn("Access is denied", msg)
        self.assertIn(["schtasks", "/Delete", "/TN", installer.TASK_NAME,
                       "/F"], calls)
        detached.assert_called_once()
        lnk.assert_called_once()

    def test_both_fallbacks_fail_recreates_task_and_warns(self):
        msg, calls, detached, lnk, _, _, _ = self._install(
            uncap=False, shortcut=False)
        self.assertIn("re-run `codex-autoresume install`", msg)
        self.assertIn("elevated terminal", msg)
        self.assertEqual(
            len([c for c in calls if c[:2] == ["schtasks", "/Create"]]), 2)
        self.assertIn(["schtasks", "/Run", "/TN", installer.TASK_NAME], calls)
        detached.assert_called_once()
        lnk.assert_called_once()

    def test_denied_task_never_probes_the_cap(self):
        msg, calls, detached, lnk, _, _, ensure = self._install(create_rc=1)
        self.assertIn("denied", msg)
        self.assertIn("Access is denied", msg)
        ensure.assert_not_called()
        detached.assert_called_once()
        lnk.assert_called_once()


if __name__ == "__main__":
    unittest.main()
