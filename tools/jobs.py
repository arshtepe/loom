#!/usr/bin/env python3
"""Put a job that no Claude session started on the background-jobs board (loom/jobs.py), for as long as it runs.

Claude sessions' background commands are recorded by the hooks. A Windows scheduled task, a .cmd pipeline or a cron
job never passes through a hook, so it would be invisible to the sessions deciding whether the machine is free.
Wrap it:

    python ~/.loom/tools/jobs.py run --what "nightly render" -- cmd /c render.cmd

The job is listed while the command runs and removed when it exits (also on failure or Ctrl-C). The command runs
even when the board cannot be written: it is information, never a gate. Exit code: the command's own.
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from loom import jobs  # noqa: E402
from loom.redaction import redact  # noqa: E402


def board(fn, *args) -> None:
    try:
        fn(*args)
    except Exception as e:  # noqa: BLE001
        print(f"jobs: board not updated ({type(e).__name__}); running anyway", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="op", required=True)
    r = sub.add_parser("run")
    r.add_argument("--what", required=True, help="what the job is, as other sessions should read it")
    r.add_argument("--session", default="", help="defaults to task:<hostname>")
    r.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("give the command after --")
    # one id per run: jobs that share an 8-character id prefix count as one session (and end together)
    sess = a.session or f"task-{uuid.uuid4().hex[:8]}"
    jid = f"ext-{uuid.uuid4().hex[:12]}"
    board(jobs.start, sess, jid, redact(f"{a.what} (on {socket.gethostname()})"), os.getcwd())
    try:
        return subprocess.call(cmd)
    except KeyboardInterrupt:
        return 130
    finally:
        board(jobs.end, jid)


if __name__ == "__main__":
    from loom import env
    env.utf8_stdio()
    sys.exit(main())
