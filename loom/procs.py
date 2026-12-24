"""Is that process still running? A queue place or a hold (resources.py) belongs to a process, and is worth nothing once
the process is gone. A pid alone is not enough, since the system gives it to somebody else later, so a process is named
by its pid and the moment it started.

Windows: never os.kill(pid, 0), which ends the process there. Everywhere: "cannot tell" counts as running, because
giving a busy GPU to a second job is worse than waiting for the hold to expire."""
from __future__ import annotations

import os
import subprocess

UNKNOWN = "?"

if os.name == "nt":
    import ctypes
    from ctypes import wintypes as w

    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _k.OpenProcess.argtypes, _k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    _k.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    _k.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
    _k.CloseHandle.argtypes = [w.HANDLE]
    _k.CreateToolhelp32Snapshot.argtypes, _k.CreateToolhelp32Snapshot.restype = [w.DWORD, w.DWORD], w.HANDLE

    class _Entry(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("pri", w.LONG),
                    ("flags", w.DWORD), ("exe", w.WCHAR * 260)]

    _k.Process32FirstW.argtypes = _k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(_Entry)]

    def _born(pid: int) -> str | None:
        h = _k.OpenProcess(0x1000, False, pid)                       # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return UNKNOWN if ctypes.get_last_error() == 5 else None     # access denied: it is there
        try:
            code, t = w.DWORD(), [w.FILETIME() for _ in range(4)]
            if not _k.GetExitCodeProcess(h, ctypes.byref(code)):
                return UNKNOWN
            if code.value != 259:                                    # STILL_ACTIVE
                return None
            if not _k.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
                return UNKNOWN
            return str((t[0].dwHighDateTime << 32) + t[0].dwLowDateTime)
        finally:
            _k.CloseHandle(h)

    def born(pids) -> dict:
        """{pid: when it started} for the ones that run."""
        return {p: b for p, b in ((p, _born(p)) for p in set(pids)) if b}

    def left_behind(parents: dict) -> bool:
        """Whether a process started by one of `parents` ({pid: born}) still runs. Ending a job from outside often ends
        only the first processes of its tree, and the rest works on. Not counted: this process and what it was started
        through, because the queue server that asks may itself have been started by the job."""
        own = {os.getpid(), os.getppid()}
        snap = _k.CreateToolhelp32Snapshot(2, 0)
        if snap in (None, w.HANDLE(-1).value):
            return False
        try:
            e, more = _Entry(), True
            e.dwSize = ctypes.sizeof(_Entry)
            more = _k.Process32FirstW(snap, ctypes.byref(e))
            while more:
                since = parents.get(e.parent)
                if since and e.pid not in parents and e.pid not in own:
                    b = _born(e.pid)
                    # a child is younger than its parent; an older one belongs to an earlier process with that pid
                    if b and (UNKNOWN in (b, since) or int(b) >= int(since)):
                        return True
                more = _k.Process32NextW(snap, ctypes.byref(e))
            return False
        finally:
            _k.CloseHandle(snap)
else:
    def born(pids) -> dict:
        """{pid: when it started} for the ones that run."""
        pids = sorted({int(p) for p in pids})
        if not pids:
            return {}
        try:
            r = subprocess.run(["ps", "-o", "pid=,stat=,lstart=", "-p", ",".join(map(str, pids))], capture_output=True,
                               encoding="utf-8", errors="replace", timeout=10, env=dict(os.environ, LC_ALL="C"))
        except (OSError, subprocess.SubprocessError):
            return dict.fromkeys(pids, UNKNOWN)
        out = {}
        for line in r.stdout.splitlines():
            pid, stat, started = line.split(None, 2)
            if not stat.startswith("Z"):                             # ended, only not yet collected by its parent
                out[int(pid)] = " ".join(started.split())
        return out

    def left_behind(parents: dict) -> bool:
        return False                                                 # an orphan's parent is process 1 here: not known


def running(who: list, now: dict) -> bool:
    """Whether [pid, born] is among the running processes `now` (from born())."""
    b = now.get(who[0])
    return bool(b) and (b == who[1] or UNKNOWN in (b, who[1]))


def myself() -> list:
    return [os.getpid(), born([os.getpid()]).get(os.getpid(), UNKNOWN)]
