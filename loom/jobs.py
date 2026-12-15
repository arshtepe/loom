"""The background-jobs board: which jobs sessions on this machine run. Any Bash call run in the background is
recorded by the PreToolUse hook and ended by its completion notice (shared resources should work without a rule per
resource), so a session about to start its own job sees what else runs here. A job whose end was never
seen (a crashed session) drops off after JOB_MAX_S; SessionEnd removes the session's jobs."""
from __future__ import annotations

import os
import time

from loom import env, filestate, presence

env.use_memex()
import pathkey  # noqa: E402

STORE = os.environ.get("LESSONS_JOBS_FILE") or env.state_file("jobs.json")
JOB_MAX_S = float(os.environ.get("LESSONS_JOB_MAX_S", str(12 * 3600)))
HEADING = ("Background jobs other sessions are running on this machine (check they do not use what your job "
           "needs, e.g. the GPU, a port, a test server, before you start it):")
SHOWN = 5


def _load() -> dict:
    return filestate.load(STORE, {})


def start(session: str, jid: str, what: str, cwd: str = "", device: str | None = None, ttl_s: float = 0,
          unless_listed: str = "") -> bool:
    """Put a job on the board, or renew it (same id: keeps its start, pushes its expiry). `ttl_s` > 0: the job drops off
    unless renewed within that time, for a process that can die without saying so. `unless_listed`: skip it when this
    session already lists a job whose text contains that string (a script the session's own background command runs,
    announcing itself from inside). Returns whether the job is on the board."""
    now = time.time()
    same = presence.same_session
    with filestate.locked(STORE):
        _jobs = _load()
        if unless_listed and jid not in _jobs and any(unless_listed in j["what"] for k, j in _jobs.items()
                                                      if k != jid and same(j["session"], session)):
            return False
        j = _jobs.setdefault(jid, {"started": now, "session": session})
        j.update(what=" ".join(what.split())[:160], cwd=cwd, device=j.get("device") or device or env.LOCAL_DEVICE)
        if ttl_s > 0:
            j["expires"] = now + ttl_s
        filestate.save(STORE, _jobs)
        return True


def end(jid: str) -> bool:
    with filestate.locked(STORE):
        _jobs = _load()
        gone = _jobs.pop(jid, None) is not None
        if gone:
            filestate.save(STORE, _jobs)
        return gone


def end_session(session: str) -> int:
    with filestate.locked(STORE):
        _jobs = _load()
        mine = [k for k, j in _jobs.items() if presence.same_session(j["session"], session)]
        for k in mine:
            _jobs.pop(k)
        if mine:
            filestate.save(STORE, _jobs)
        return len(mine)


def running(exclude: str | None = None, device: str | None = None) -> list[dict]:
    """Running jobs, newest first, from every session but `exclude`, on `device` (default: this server's own)."""
    now = time.time()
    device = device or env.LOCAL_DEVICE
    out = []
    with filestate.locked(STORE):
        _jobs = _load()
        for jid, j in _jobs.items():
            if (exclude and presence.same_session(j["session"], exclude)) or j.get("device", env.LOCAL_DEVICE) != device:
                continue
            if now - j["started"] < JOB_MAX_S and j.get("expires", now + 1) > now:
                where = pathkey.basename(j["cwd"]) if j.get("cwd") else ""
                out.append({"id": jid, "session": j["session"], "what": j["what"], "started": j["started"],
                            "line": f"{j['session'][:8]}{' in ' + where if where else ''}: {j['what']} "
                                    f"(running {round((now - j['started']) / 60)}m)"})
    out.sort(key=lambda j: -j["started"])
    return out
