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
import threading

if os.name == "nt":
    import msvcrt

    def _lock(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)      # retries for ~10 s, then raises

    def _unlock(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fh) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)

    def _unlock(fh) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

_threads: dict = {}
_mu = threading.Lock()


@contextlib.contextmanager
def locked(path: str):
    with _mu:
        t = _threads.setdefault(path, threading.RLock())
    with t:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path + ".lock", "a+", encoding="utf-8") as fh:
            _lock(fh)
            try:
                yield
            finally:
                _unlock(fh)


def load(path: str, default: dict) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else dict(default)
    except (OSError, ValueError):
        return json.loads(json.dumps(default))


def save(path: str, data: dict) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        pass                    # the board is information: a failed write never fails the caller's tool call
