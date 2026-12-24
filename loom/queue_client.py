"""Talking to the queue server (queue_server.py), and starting it when there is none.

Nobody installs or watches the server: whoever needs it and does not find it starts it, one starter at a time. A process
that waits keeps its connection open, and when that breaks, for whatever reason, comes here again."""
from __future__ import annotations

import json
import os
import random
import signal
import socket
import subprocess
import sys
import time

from loom import env, procs

BUILD = 1                          # raise with every change of the server: a newer client has an older server replaced
FOLDER = os.environ.get("LOOM_QUEUE_DIR") or env.STATE
SILENCE = float(os.environ.get("LOOM_QUEUE_SILENCE", "90"))      # the server says something every 20 s; this is broken
HELLO_WAIT = float(os.environ.get("LOOM_QUEUE_HELLO_WAIT", "30"))


def path(name: str) -> str:
    os.makedirs(FOLDER, mode=0o700, exist_ok=True)
    return os.path.join(FOLDER, name)


class NoServer(OSError):
    pass


class Stuck(OSError):
    """The server's process is there and does not answer."""


def address() -> dict | None:
    """Where the newest server listens. Every server writes a file of a new name: on Windows a file cannot be replaced
    while somebody reads it, and here everybody reads at once when a server went away."""
    try:
        names = sorted((n for n in os.listdir(FOLDER) if n.startswith("queue-server-") and n.endswith(".json")), reverse=True)
    except OSError:
        return None
    for n in names[:1]:
        try:
            with open(os.path.join(FOLDER, n), encoding="utf-8") as fh:
                a = json.load(fh)
            return a if isinstance(a, dict) and a.get("port") and a.get("token") else None
        except (OSError, ValueError):
            return None
    return None


class Conn:
    """One connection: lines of JSON each way."""

    def __init__(self, a: dict, wait: float = HELLO_WAIT):
        self.buf = b""
        self.sock = socket.create_connection(("127.0.0.1", int(a["port"])), timeout=min(10.0, wait))
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            r = self.ask({"op": "hello", "token": a["token"], "build": BUILD}, wait)
        except (socket.timeout, TimeoutError):
            self.close()
            raise Stuck("the queue server does not answer") from None
        except BaseException:
            self.close()
            raise
        if not r.get("ok"):
            self.close()
            raise OSError(f"the queue server refused: {r.get('error')}")
        self.build = r.get("build", 0)

    def send(self, m: dict) -> None:
        self.sock.sendall(json.dumps(m).encode() + b"\n")

    def recv(self, wait: float | None) -> dict:
        """The next message; TimeoutError after `wait` seconds, OSError when the connection is gone."""
        end = None if wait is None else time.monotonic() + wait
        while b"\n" not in self.buf:
            left = None if end is None else end - time.monotonic()
            if left is not None and left <= 0:
                raise TimeoutError("no word from the queue server")
            self.sock.settimeout(left)
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                raise TimeoutError("no word from the queue server") from None
            if not chunk:
                raise ConnectionError("the queue server closed the connection")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def ask(self, m: dict, wait: float = 30.0) -> dict:
        """Send, and wait for the answer to it; what the server says on its own in between is skipped."""
        self.send(m)
        end = time.monotonic() + wait
        while True:
            r = self.recv(max(0.01, end - time.monotonic()))
            if "event" not in r:
                return r

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def _try_lock(name: str):
    """The open, locked file, or None when another process holds it. The system frees it when the process dies."""
    fh = open(path(name), "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def note(text: str) -> None:
    """One line in the server's log."""
    try:
        p = path("queue-server.log")
        if os.path.exists(p) and os.path.getsize(p) > 1_000_000:
            os.replace(p, p + ".1")
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {text}\n")
    except OSError:
        pass


def _spawn() -> subprocess.Popen:
    # not through the python.exe of a virtual environment, which is a process of its own that starts the real one
    python = getattr(sys, "_base_executable", None) or sys.executable
    cmd = [python if os.path.exists(python) else sys.executable, os.path.join(env.ROOT, "mcp_server.py"), "--shared"]
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True,
                "cwd": os.path.expanduser("~"), "env": {k: v for k, v in os.environ.items() if k != "LOOM_HOLDING"}}
    if os.name != "nt":
        return subprocess.Popen(cmd, start_new_session=True, **kw)
    # outlive the session that happened to start it, and get processor time next to whatever saturates the machine
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.ABOVE_NORMAL_PRIORITY_CLASS
    try:
        return subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw)
    except OSError:
        return subprocess.Popen(cmd, creationflags=flags, **kw)


def _start() -> None:
    """Start the server unless somebody else is doing it, or one is there already and only not ready yet."""
    mine = _try_lock("queue-server.starting")
    if not mine:
        return
    try:
        free = _try_lock("queue-server.lock")
        if not free:
            return
        free.close()
        before, child = address(), _spawn()
        end = time.monotonic() + 60
        while time.monotonic() < end and child.poll() is None:
            a = address()
            if a and a != before:
                return
            time.sleep(0.05)
    finally:
        mine.close()


def _end_stuck(a: dict) -> None:
    """A server that holds its lock and answers nobody keeps every queue still: end it, so the next one can start. What
    is granted is in its file."""
    who = [a.get("pid"), a.get("born")]
    if who[0] and procs.running(who, procs.born([who[0]])) and address() == a:
        note(f"server {who[0]} answers nobody: ended by {os.getpid()}")
        try:
            os.kill(who[0], signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
        except OSError:
            pass


def connect(start: bool = True, patience: float = 120.0, hello: float = HELLO_WAIT) -> Conn:
    """A connection to the server, started if need be. NoServer when there is none and start is False."""
    end, pause, stuck = time.monotonic() + patience, 0.05, 0
    while True:
        a = address()
        if a:
            try:
                c = Conn(a, hello)
                if c.build >= BUILD or not start:
                    return c
                try:
                    c.ask({"op": "retire", "build": BUILD}, 10)      # an older server: it saves, ends, and is replaced
                except (OSError, ValueError):
                    pass
                c.close()
            except Stuck:
                stuck += 1
                if start and stuck >= 3:
                    _end_stuck(a)
                    stuck = 0
            except (OSError, ValueError):
                pass
        if not start:
            raise NoServer("no queue server runs")
        _start()
        if time.monotonic() >= end:
            raise NoServer(f"the queue server could not be reached for {patience:.0f} s (see {path('queue-server.log')})")
        time.sleep(random.uniform(0.5, 1.0) * pause)
        pause = min(1.0, pause * 1.6)


def call(m: dict, start: bool = True, wait: float = 30.0, patience: float = 60.0) -> dict:
    """One question on a connection of its own, asked again when the server goes away in between."""
    end = time.monotonic() + patience
    while True:
        c = connect(start, max(1.0, end - time.monotonic()), min(HELLO_WAIT, wait))
        try:
            return c.ask(m, wait)
        except (OSError, ValueError):
            if not start or time.monotonic() >= end:
                raise
        finally:
            c.close()
