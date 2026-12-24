"""Shared machine resources that are not paths: a GPU a video render saturates, the LAN LLM box, a device.

Path claims (locks.py) say "I'm working in this folder". Some things sessions compete for are not folders: two
sessions rendering video on the same GPU both crawl, and a batch job on the LAN LLM box changes what the live
memory selector picks. A resource has a capacity in units; a hold takes some of them.

  capacity 1                 exclusive: one holder at a time (gpu)
  capacity N                 limited: holders share N units, each taking `units` (a pool of simulators)

First come, first served, and a small job cannot keep jumping ahead of a big one. Who holds what and who waits is the
queue server's business (queue_server.py, one per computer, started by whoever needs it); this is how to ask it:

  acquire()  a session's lock. Never waits: it is granted, or the session has a place in the line and asks again. It ends
             after `ttl_s` unless renewed by asking again; a place lapses when not asked for within QUEUE_TTL.
             With job=new_job(), for a script that asks in a loop: a lock and a place of that process, which last as long
             as it runs.
  release()  the session's locks and places, or with `token` (from acquire) or `job` exactly that one.
  status()   who holds and who waits.

`tools/resource.py run` is the third way: a job with a connection of its own that is told when it is its turn.
Resources are declared in resources.json; an undeclared name works too, as an exclusive resource."""
from __future__ import annotations

import json
import os
import re
import time
import uuid

from loom import env, procs, queue_client as qc
from loom.presence import same_session

CONFIG = os.environ.get("LESSONS_RESOURCES_CONFIG") or env.config_file("resources.json")
DEFAULT_TTL = float(os.environ.get("LESSONS_RESOURCE_TTL", str(60 * 60)))
QUEUE_TTL = float(os.environ.get("LESSONS_RESOURCE_QUEUE_TTL", str(15 * 60)))
NAMED = re.compile(r"-[^-]*[g-z_]")          # what follows a session id when somebody added a name: not more of a UUID
PLAIN = re.compile(r"[0-9a-f-]{8,}")


def config() -> dict:
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return {}


def spec(name: str) -> dict:
    c = config()
    r = (c.get("resources") or {}).get(name) or {}
    return {"capacity": int(r.get("capacity") or c.get("default_capacity") or 1), "about": r.get("about") or "",
            "declared": name in (c.get("resources") or {})}


def clean(session: str, resource: str, units: int) -> tuple:
    return (session or "").strip()[:40], (resource or "").strip().lower(), max(1, int(units or 1))


def same_holder(a: str, b: str) -> bool:
    """same_session(), except that an id with a name added to it ("23b88e63-gen") is somebody else than the bare one: on
    2026-11-23 such a session was given the hold of the session it was named after."""
    short, long = sorted(((a or "").strip().lower(), (b or "").strip().lower()), key=len)
    return same_session(a, b) and not NAMED.match(long[len(short):])


def view(name: str, now: float, st: dict) -> dict:
    """One resource for people. Session ids are cut to 12 characters: scripts compare them with their own."""
    sp = spec(name)
    holds = [h for h in st["holds"] if h["resource"] == name]
    queue = sorted((q for q in st["queue"] if q["resource"] == name), key=lambda q: q["since"])
    return {"resource": name, "capacity": sp["capacity"], "about": sp["about"], "declared": sp["declared"],
            "used": sum(h["units"] for h in holds), "free": sp["capacity"] - sum(h["units"] for h in holds),
            "holders": [{"session": h["session"][:12], "units": h["units"], "purpose": h.get("purpose"),
                         "held_min": round((now - h["since"]) / 60, 1),
                         "expires_in_min": round((h["expires"] - now) / 60, 1) if h.get("expires") else None} for h in holds],
            "queue": [{"session": q["session"][:12], "units": q["units"], "purpose": q.get("purpose"),
                       "waiting_min": round((now - q["since"]) / 60, 1)} for q in queue]}


def rows(st: dict, resource: str | None = None) -> list:
    names = [resource.strip().lower()] if resource else sorted(
        set((config().get("resources") or {}).keys()) | {e["resource"] for e in st["holds"] + st["queue"]})
    now = time.time()
    return [view(n, now, st) for n in names]


def new_job() -> dict:
    """What makes the calling process a job of its own: pass it to acquire() and release()."""
    return {"key": "j" + uuid.uuid4().hex[:15], "proc": procs.myself(), "since": time.time()}


def acquire(session: str, resource: str, units: int = 1, purpose: str = "", ttl_s: float | None = None,
            queue: bool = True, job: dict | None = None) -> dict:
    """Grant `units` of `resource`, renew this session's (or job's) hold, or queue. Never waits. A grant carries "token",
    which alone gives it back or renews it, and "fence", a number no earlier grant had."""
    session, resource, units = clean(session, resource, units)
    if not session or not resource:
        raise ValueError("session and resource are required")
    r = qc.call({"op": "ask", "session": session, "resource": resource, "units": units, "purpose": purpose, "ttl": ttl_s,
                 "queue": queue, **(job or {})})
    if "granted" not in r:
        raise OSError(r.get("error") or "no answer from the queue server")
    return r


def _anything_to_release() -> bool:
    try:
        with open(qc.path("queue-state.json"), encoding="utf-8") as fh:
            if json.load(fh)["holds"]:
                return True
    except (OSError, ValueError, KeyError):
        pass
    from loom.old_lines import OldLines
    return bool(OldLines([qc.path("resources.json"), qc.path("resource-queue.json")]).in_use())


def release(session: str, resource: str | None = None, job: dict | None = None, token: str | None = None) -> dict:
    """Drop holds and queue places, on one resource or all of them. A session's jobs that still run keep theirs
    ("running" in the answer), or the next job would start beside them."""
    m = {"op": "release", "session": session, "resource": resource or "", "key": token or (job or {}).get("key")}
    try:
        r = qc.call(m, start=bool(qc.address()) or _anything_to_release())
    except qc.NoServer:
        r = {}
    if r.get("error"):
        raise OSError(r["error"])
    return {"released": r.get("released", []), "left_queue": r.get("left_queue", []), "running": r.get("running", [])}


def status(resource: str | None = None) -> list:
    """Every declared resource plus any in use, or just one. Starts no server: hooks ask this all the time."""
    try:
        return qc.call({"op": "status", "resource": resource}, start=False, wait=3)["rows"]
    except (OSError, ValueError, KeyError):
        pass
    from loom.old_lines import OldLines, alive
    st: dict = {"holds": [], "queue": []}
    try:                                                   # what the last server wrote down, if its owners still run
        with open(qc.path("queue-state.json"), encoding="utf-8") as fh:
            st["holds"] = alive([dict(h, job=bool(h.get("proc")), expires=h["expires"] or 0) for h in json.load(fh)["holds"]])
    except (OSError, ValueError, KeyError):
        pass
    old = OldLines([qc.path("resources.json"), qc.path("resource-queue.json")])
    was = old.entries(patience=1.0) if old.in_use() else {"holds": [], "queue": []}
    return rows({"holds": was["holds"] + st["holds"], "queue": was["queue"] + st["queue"]}, resource)
