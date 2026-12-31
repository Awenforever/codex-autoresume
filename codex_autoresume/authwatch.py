"""Watch Codex auth.json for writes; wake the daemon on account switches."""

from __future__ import annotations

import ctypes
import os
import struct
import threading
import time


def signature(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, getattr(st, "st_ino", 0))


def notify_names(raw: bytes):
    """Yield FILE_NOTIFY_INFORMATION file names from a read buffer."""
    off = 0
    n = len(raw)
    while off + 12 <= n:
        next_off = struct.unpack_from("<I", raw, off)[0]
        name_len = struct.unpack_from("<I", raw, off + 8)[0]
        start = off + 12
        end = min(n, start + name_len)
        if name_len and end > start:
            yield raw[start:end].decode("utf-16-le", "ignore")
        if next_off <= 0:
            break
        off += next_off
        if off <= 0 or off >= n:
            break


class AuthWatcher:
    def __init__(self, auth_path: str, callback, interval: float = 1.0):
        self.auth_path = auth_path
        self.callback = callback
        self.interval = interval
        self._stop = threading.Event()
        self._last = signature(auth_path)
        self._thread = None

    def start(self):
        target = self._watch_windows if os.name == "nt" else self._watch_poll
        self._thread = threading.Thread(
            target=target, name="cxr-authwatch", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop.set()

    def _changed(self) -> bool:
        cur = signature(self.auth_path)
        if cur is None or cur == self._last:
            return False
        self._last = cur
        try:
            self.callback()
        except Exception:
            pass
        return True

    def _watch_poll(self) -> None:
        while not self._stop.wait(self.interval):
            self._changed()

    def _watch_windows(self) -> None:
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        FILE_LIST_DIRECTORY = 0x0001
        FILE_SHARE_RWD = 0x1 | 0x2 | 0x4
        OPEN_EXISTING = 3
        FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
        FILE_NOTIFY_CHANGE_FILE_NAME = 0x01
        FILE_NOTIFY_CHANGE_LAST_WRITE = 0x10
        FILE_NOTIFY_CHANGE_SIZE = 0x08
        invalid = ctypes.c_void_p(-1).value
        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
            wintypes.HANDLE]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.ReadDirectoryChangesW.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
            wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p, ctypes.c_void_p]
        k32.ReadDirectoryChangesW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        directory = os.path.dirname(os.path.abspath(self.auth_path))
        target = os.path.basename(self.auth_path).lower()
        handle = k32.CreateFileW(
            directory, FILE_LIST_DIRECTORY, FILE_SHARE_RWD, None,
            OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
        if not handle or handle == invalid:
            self._watch_poll()
            return
        flags = (FILE_NOTIFY_CHANGE_FILE_NAME
                 | FILE_NOTIFY_CHANGE_LAST_WRITE
                 | FILE_NOTIFY_CHANGE_SIZE)
        buf = ctypes.create_string_buffer(64 * 1024)
        try:
            while not self._stop.is_set():
                nbytes = wintypes.DWORD(0)
                ok = k32.ReadDirectoryChangesW(
                    handle, ctypes.cast(buf, ctypes.c_void_p), len(buf),
                    False, flags, ctypes.byref(nbytes), None, None)
                if not ok:
                    break
                raw = buf.raw[:nbytes.value]
                if any(name.lower().endswith(target)
                       for name in notify_names(raw)):
                    time.sleep(0.05)
                    self._changed()
        finally:
            k32.CloseHandle(handle)
        if not self._stop.is_set():
            self._watch_poll()
