"""Self-healing watchdog: restart the daemon when it is not running."""

from __future__ import annotations

import os
import subprocess
import time

LOG_NAME = "watchdog.log"


def _log(state_dir: str, message: str) -> None:
    try:
        os.makedirs(state_dir, exist_ok=True)
        path = os.path.join(state_dir, LOG_NAME)
        if os.path.exists(path) and os.path.getsize(path) > 200_000:
            with open(path, "rb") as f:
                tail = f.read()[-100_000:]
            with open(path, "wb") as f:
                f.write(tail)
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                 message))
    except OSError:
        pass


def _lock_alive(state_dir: str) -> bool:
    try:
        with open(os.path.join(state_dir, "daemon.lock"),
                  encoding="utf-8") as f:
            pid = f.read().strip()
    except OSError:
        return False
    if not pid:
        return False
    from .state import _pid_alive
    return _pid_alive(pid)


def _update_in_progress(state_dir: str) -> bool:
    """True while a self-update helper holds its job file (max 30 min)."""
    path = os.path.join(state_dir, "update_job.json")
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return False
    return 0 <= age < 1800


def _start_task(task_name: str) -> bool:
    if os.name != "nt":
        return False
    script = ("Start-ScheduledTask -TaskName '%s'"
              % task_name.replace("'", "''"))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-WindowStyle", "Hidden", "-Command", script],
            capture_output=True, text=True, timeout=30, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def check(cfg: dict, state_dir: str, probe=None, lock_alive=None,
          start_task=None) -> str:
    """Return ok | alive | started | start_failed for one watchdog tick."""
    if probe is None:
        from .cli import _panel_probe
        api = (cfg or {}).get("control_api") or {}
        host = api.get("host") or "127.0.0.1"
        port = int(api.get("port") or 8765)
        probe = lambda: _panel_probe(host, port, timeout=3.0)[0]
    reachable = probe()
    if isinstance(reachable, tuple):
        reachable = reachable[0]
    if reachable:
        return "ok"
    if _update_in_progress(state_dir):
        return "updating"
    if (lock_alive or _lock_alive)(state_dir):
        return "alive"
    from .installer import TASK_NAME
    if start_task is None:
        start_task = _start_task
    ok = bool(start_task(TASK_NAME))
    _log(state_dir, "daemon unreachable; start task rc=%s"
         % ("0" if ok else "failed"))
    return "started" if ok else "start_failed"
