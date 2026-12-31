"""Self-healing watchdog: restart the daemon when it is not running."""

from __future__ import annotations

import json
import os
import subprocess
import time

LOG_NAME = "watchdog.log"
STATE_NAME = "watchdog_state.json"
HUNG_RESTART_CHECKS = 2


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


def _load_state(state_dir: str) -> dict:
    try:
        with open(os.path.join(state_dir, STATE_NAME),
                  encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _save_state(state_dir: str, data: dict) -> None:
    path = os.path.join(state_dir, STATE_NAME)
    try:
        os.makedirs(state_dir, exist_ok=True)
        if not data:
            if os.path.exists(path):
                os.remove(path)
            return
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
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


def _run_ps(script: str, timeout: float = 40.0) -> bool:
    if os.name != "nt":
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-WindowStyle", "Hidden", "-Command", script],
            capture_output=True, text=True, timeout=timeout,
            creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _task_ps(action: str, task_name: str) -> str:
    return "%s -TaskName '%s'" % (action, task_name.replace("'", "''"))


def _start_task(task_name: str) -> bool:
    return _run_ps(_task_ps("Start-ScheduledTask", task_name))


def _restart_task(task_name: str) -> bool:
    name = task_name.replace("'", "''")
    script = ("Stop-ScheduledTask -TaskName '%s' -ErrorAction SilentlyContinue; "
              "Start-Sleep -Seconds 2; Start-ScheduledTask -TaskName '%s'"
              % (name, name))
    return _run_ps(script, timeout=60.0)


def check(cfg: dict, state_dir: str, probe=None, lock_alive=None,
          start_task=None, restart_task=None) -> str:
    """Return ok | alive | updating | started | start_failed | restarted |
    restart_failed for one watchdog tick."""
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
        _save_state(state_dir, {})
        return "ok"
    if _update_in_progress(state_dir):
        return "updating"
    if (lock_alive or _lock_alive)(state_dir):
        wd = _load_state(state_dir)
        fails = int(wd.get("panel_fail_count") or 0) + 1
        if fails < HUNG_RESTART_CHECKS:
            now = time.time()
            _save_state(state_dir, {
                "panel_fail_count": fails,
                "first_fail": wd.get("first_fail") or now,
                "last_fail": now})
            return "alive"
        from .installer import TASK_NAME
        if restart_task is None:
            restart_task = _restart_task
        ok = bool(restart_task(TASK_NAME))
        _save_state(state_dir, {})
        _log(state_dir, "panel unreachable for %d checks while daemon lock "
             "alive; restart task rc=%s" % (fails, "0" if ok else "failed"))
        return "restarted" if ok else "restart_failed"
    from .installer import TASK_NAME
    if start_task is None:
        start_task = _start_task
    ok = bool(start_task(TASK_NAME))
    _save_state(state_dir, {})
    _log(state_dir, "daemon unreachable; start task rc=%s"
         % ("0" if ok else "failed"))
    return "started" if ok else "start_failed"
