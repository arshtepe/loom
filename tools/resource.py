#!/usr/bin/env python3
"""Shared machine resources from the shell (loom/resources.py, config/resources.json).

    python3 ~/.loom/tools/resource.py status [gpu]
    python3 ~/.loom/tools/resource.py acquire gpu --session <id> --purpose "render intro video" [--units 1] [--ttl 60]
    python3 ~/.loom/tools/resource.py release [gpu] --session <id> [--token <from acquire>]
    python3 ~/.loom/tools/resource.py run gpu --session <id> --purpose "render" [--wait 1800] -- ffmpeg -i in.mov ...

`run` is the one to use for jobs: it waits in the queue (up to --wait seconds, 0 = give up at once), runs the
command once granted, holds the resource for as long as the command runs, and releases it on exit, failure or
Ctrl-C. Every `run` is a place of its own in the line, also two of one session; one whose session took the resource
itself (`acquire`) runs under that hold. A killed job loses its place at once, or once its command has ended too. The command finds the number
of its grant in LOOM_FENCE; it only ever goes up.
Exit codes: the command's own; 75 when the resource never became free in time.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from loom import procs, queue_client as qc, resources  # noqa: E402

EX_TEMPFAIL = 75


def show(r: dict) -> str:
    rows = [f"{r['resource']}: {r['used']}/{r['capacity']} in use"]
    rows += [f"  held by {h['session']} x{h['units']} for {h['held_min']} min: {h.get('purpose') or '-'}" for h in r["holders"]]
    rows += [f"  waiting #{i + 1}: {q['session']} x{q['units']}: {q.get('purpose') or '-'}" for i, q in enumerate(r["queue"])]
    if r.get("waiting", 0) > len(r["queue"]):
        rows.append(f"  and {r['waiting'] - len(r['queue'])} more waiting")
    return "\n".join(rows)


def say(text: str) -> None:
    print(f"resource: {text}", file=sys.stderr, flush=True)


def leave(conn, job: dict) -> None:
    """Out of the line, now and not only when this process has ended."""
    if conn:
        try:
            conn.ask({"op": "release", "key": job["key"]}, 5)
        except (OSError, ValueError):
            pass
        conn.close()


def wait_for_turn(a, job: dict) -> dict | int:
    """Stand in line until it is this job's turn. The grant (its connection under "conn"), or an exit code."""
    name, end, shown, lost = a.resource.strip().lower(), time.monotonic() + a.wait, None, False
    join = {"op": "join", "session": a.session, "resource": name, "units": a.units, "purpose": a.purpose, **job}
    while True:
        conn = None
        try:
            conn = qc.connect(patience=max(20.0, min(120.0, end - time.monotonic())))
            conn.send(join)
            while True:
                left = end - time.monotonic()
                # the first answer comes after a real try, also with --wait 0
                m = conn.recv(qc.SILENCE if shown is None and not lost else max(0.01, min(qc.SILENCE, left)))
                if m.get("event") == "granted":
                    return dict(m, conn=conn)
                if m.get("error"):
                    if m.get("again"):
                        raise OSError(m["error"])
                    say(m["error"])
                    return 2
                if m.get("event") == "waiting":
                    lost = False
                    if m["position"] != shown:
                        shown = m["position"]
                        say(f"waiting for {name}, #{shown} in queue" + (f"\n{show(m)}" if "holders" in m else ""))
                    if end - time.monotonic() <= 0:
                        raise TimeoutError
        except KeyboardInterrupt:
            leave(conn, job)
            return 130
        except (OSError, ValueError) as e:
            if time.monotonic() < end:
                if conn:
                    conn.close()                               # the place is kept for a while: this comes right back
            else:
                leave(conn, job)
                try:
                    r = resources.status(name)[0]
                except (OSError, IndexError):
                    r = None
                say(f"{name} still busy after {a.wait:.0f}s" + (f"\n{show(r)}" if r else ""))
                return EX_TEMPFAIL
            if not lost and not isinstance(e, TimeoutError):
                say(f"lost the queue server ({e}), asking again")
            lost = True


class Hold:
    """A grant while its command runs: the connection says that this job is alive, and is made again when it breaks. The
    job itself never waits for any of it."""

    def __init__(self, a, job: dict, grant: dict):
        self.a, self.job, self.fence, self.conn = a, job, grant.get("fence"), grant["conn"]
        self.child, self.done, self.mu = None, threading.Event(), threading.Lock()
        threading.Thread(target=self.stay, daemon=True).start()

    def started(self, pid: int) -> None:
        """While the command runs the hold stands, also when this process is killed."""
        self.child = [pid, procs.born([pid]).get(pid, procs.UNKNOWN)]
        try:
            self.conn.send({"op": "child", "key": self.job["key"], "child": self.child})
        except OSError:
            pass                                               # stay() tells the next server

    def stay(self) -> None:
        while not self.done.is_set():
            try:
                self.conn.recv(qc.SILENCE)
            except (OSError, ValueError):
                self.conn.close()
                while not self.done.is_set():
                    try:
                        c = qc.connect(patience=60)
                        c.send({"op": "attach", "session": self.a.session, "resource": self.a.resource, "units": self.a.units,
                                "purpose": self.a.purpose, "fence": self.fence, "child": self.child, **self.job})
                        self.conn = c
                        break
                    except (OSError, ValueError):
                        self.done.wait(2)

    def end(self) -> None:
        self.done.set()
        try:
            qc.call({"op": "release", "key": self.job["key"]}, patience=30)
        except (OSError, ValueError) as e:
            say(f"could not give back {self.a.resource} ({e}); it is free once this process has ended")
        self.conn.close()


def run_command(command: list, holding: dict, hold: Hold | None) -> int:
    proc = None
    try:
        extra = {"LOOM_HOLDING": ",".join(f"{k}:{v}" for k, v in holding.items())}
        if hold and hold.fence:
            extra["LOOM_FENCE"] = str(hold.fence)
        proc = subprocess.Popen(command, env=dict(os.environ, **extra))
        signal.signal(signal.SIGTERM, lambda *_: proc.terminate())
        if hold:
            hold.started(proc.pid)
        return proc.wait()
    except OSError as e:
        say(f"cannot start {command[0]}: {e}")
        return 127
    except KeyboardInterrupt:
        if proc:
            proc.terminate()
            return proc.wait()
        return 130
    finally:
        if hold:
            hold.end()


def run(a, command: list) -> int:
    name, words = a.resource.strip().lower(), " ".join(command)
    holding = dict(x.rsplit(":", 1) for x in os.environ.get("LOOM_HOLDING", "").split(",") if ":" in x)
    if int(holding.get(name, 0)) >= a.units:               # started by a job that has it: waiting for that job never ends
        say(f"{name} is held by the job this runs in, running: {words}")
        return run_command(command, holding, None)
    job = resources.new_job()
    r = wait_for_turn(a, job)
    if isinstance(r, int):
        return r
    holding[name] = a.units
    if r.get("covered"):
        r["conn"].close()
        say(f"{name} granted to {a.session} (under the hold the session took itself), running: {words}")
        return run_command(command, holding, None)
    say(f"{name} granted to {a.session}, running: {words}")
    return run_command(command, holding, Hold(a, job, r))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "acquire", "release", "run"])
    ap.add_argument("resource", nargs="?", default="")
    ap.add_argument("--session", default=f"cli-{os.getpid():06d}", help="your Claude session id (a CLI id otherwise)")
    ap.add_argument("--purpose", default="")
    ap.add_argument("--units", type=int, default=1)
    ap.add_argument("--ttl", type=float, default=60, help="acquire: minutes the hold lasts without renewal")
    ap.add_argument("--token", default="", help="release: exactly the hold this token was given for")
    ap.add_argument("--wait", type=float, default=1800, help="run: seconds to wait in the queue")
    argv = sys.argv[1:]
    command = argv[argv.index("--") + 1:] if "--" in argv else []     # everything after -- is the job, untouched
    a = ap.parse_args(argv[:argv.index("--")] if "--" in argv else argv)

    if a.cmd == "status":
        print("\n".join(show(r) for r in resources.status(a.resource or None)) or "nothing declared or in use")
        return 0
    if a.cmd == "release":
        print(resources.release(a.session, a.resource or None, token=a.token or None))
        return 0
    if not a.resource:
        ap.error("a resource name is required")
    if a.cmd == "acquire":
        try:
            r = resources.acquire(a.session, a.resource, a.units, a.purpose, a.ttl * 60)
        except ValueError as e:
            r = {"error": str(e)}
        if r.get("error"):
            say(r["error"])
            return 2
        print(("GRANTED" if r["granted"] else f"WAIT (#{r.get('position')})") + "\n" + show(r))
        if r.get("token"):
            print(f"token: {r['token']}")
        return 0 if r["granted"] else EX_TEMPFAIL
    if not command:
        ap.error("run needs a command after --")
    return run(a, command)


if __name__ == "__main__":
    from loom import env
    env.utf8_stdio()
    try:
        sys.exit(main())
    except OSError as e:
        say(f"{e}; try again")
        sys.exit(EX_TEMPFAIL)
