"""One JSON state file shared by many processes: every hook call and every session's MCP server is its own process,
so a store reads the file, changes it and writes it back while holding an exclusive lock on `<file>.lock`.

    with locked(PATH):         # blocks other processes (and threads) until the block ends
        st = load(PATH, {...})
        ...
        save(PATH, st)
"""
from __future__ import annotations

import contextlib
import json
import os
import random
import threading
import time

# seconds to wait for a lock before TimeoutError (a hook has about that long); without a time of its own only on Windows
LOCK_WAIT = float(os.environ.get("LESSONS_LOCK_WAIT", "10"))

if os.name == "nt":
    import msvcrt

    def _lock(fh, patience: float) -> None:
        """Not LK_LOCK: that looks once a second, ten times, and then fails with "Resource deadlock avoided". On
        2026-12-23 a queue of 44 jobs kept a lock busy about half the time, and dozens of them died that way."""
        deadline = time.monotonic() + patience
        while True:
            fh.seek(0)
            try:
                return msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{fh.name} is still locked after {patience:.0f} s") from None
            time.sleep(random.uniform(0.02, 0.1))

    def _unlock(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fh, patience: float) -> None:
        """Waits as long as it takes, unless the caller named a time: a hook's turn comes, and the system counts for it."""
        if patience >= LOCK_WAIT:
            return fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        deadline = time.monotonic() + patience
        while True:
            try:
                return fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{fh.name} is still locked after {patience:.0f} s") from None
            time.sleep(0.05)

    def _unlock(fh) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

_threads: dict = {}
_mu = threading.Lock()


@contextlib.contextmanager
def locked(path: str, patience: float | None = None):
    with _mu:
        t = _threads.setdefault(path, threading.RLock())
    with t:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path + ".lock", "a+", encoding="utf-8") as fh:
            _lock(fh, LOCK_WAIT if patience is None else patience)
            try:
                yield
            finally:
                _unlock(fh)


def load(path: str, default: dict, strict: bool = False) -> dict:
    """The file's content, or `default`. strict: a file that is there but cannot be opened just now is an OSError, for a
    caller that writes back what it read and would wipe the rest."""
    for left in range(40 if strict else 0, -1, -1):
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else dict(default)
        except (FileNotFoundError, ValueError):
            break
        except OSError:
            if not left and strict:
                raise
            time.sleep(0.05 if left else 0)
    return json.loads(json.dumps(default))


def _replace(tmp: str, path: str) -> None:
    """os.replace; Windows refuses while another process has the file open, which a reader has for a moment."""
    for _ in range(40 if os.name == "nt" else 0):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            time.sleep(0.05)
    os.replace(tmp, path)


def save(path: str, data: dict) -> bool:
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        _replace(tmp, path)
        return True
    except OSError:
        return False            # the board is information: a failed write never fails the caller's tool call
