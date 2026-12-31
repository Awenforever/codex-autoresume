"""Best-effort desktop notifications for important guard events."""

from __future__ import annotations

import os
import subprocess


def _psq(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def desktop(title: str, message: str) -> bool:
    """Show a non-blocking Windows tray balloon; False when unsupported."""
    if os.name != "nt":
        return False
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::Information;"
        "$n.Visible=$true;"
        "$n.ShowBalloonTip(10000,%s,%s,"
        "[System.Windows.Forms.ToolTipIcon]::Info);"
        "[System.Windows.Forms.Application]::DoEvents();"
        "Start-Sleep -Milliseconds 1500;"
        "$n.Dispose()"
    ) % (_psq(title), _psq(message))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-WindowStyle", "Hidden", "-Command", script],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=flags)
        return True
    except OSError:
        return False
