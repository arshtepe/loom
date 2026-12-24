"""The two files that held the job queue before the queue server (queue_server.py), for as long as somebody uses them.

Jobs that were waiting when loom was updated keep the code they started with, and so does the MCP server of a session that
was open: they go on asking resources.json (until 2026-12-23) or resource-queue.json (one day after). The server takes
part in those files as one more client: a resource is taken in them before it is granted, and only when nobody there
holds or awaits it, so neither side ever starts beside the other and the older line goes first. A file nobody else has
written for a day is left alone from then on."""
from __future__ import annotations

import os
import time

from loom import filestate, procs
from loom.presence import same_session

SILENT = 120.0                     # a place without a process that has not asked for this long holds nobody up

KEEP = 24 * 3600.0                 # how long after somebody else's last write a file still counts
QUEUE_TTL = 15 * 60.0              # the old code dropped a place not renewed for this long
MARK = "loom-server"
EMPTY = {"holds": [], "queue": []}


def alive(entries: list) -> list:
    """Without jobs whose process is gone (resource-queue.json names it) and without what has run out."""
    now = time.time()
    who = [p for e in entries if e.get("job") for p in (e.get("proc"), e.get("child")) if p]
    there = procs.born([p[0] for p in who]) if who else {}
    out = []
    for e in entries:
        if e.get("job") and e.get("proc"):
            keep = any(procs.running(p, there) for p in (e["proc"], e.get("child")) if p)
        else:
            keep = e["expires"] > now if "expires" in e else now - e.get("seen", 0) < QUEUE_TTL
        if keep:
            out.append(e)
    return out


class OldLines:
    def __init__(self, paths: list, written: dict | None = None):
        self.paths = list(paths)
        self.others = dict(written or {})        # path -> when somebody else last wrote it
        self.mine: dict = {}                     # path -> mtime of this server's own last write
        self.cache: dict = {}

    def in_use(self) -> list:
        out = []
        for p in self.paths:
            try:
                m = os.stat(p).st_mtime
            except OSError:
                continue
            if m != self.mine.get(p):
                self.others[p] = max(m, self.others.get(p, 0))
            if time.time() - self.others.get(p, 0) < KEEP:
                out.append(p)
        return out

    def _change(self, path: str, change) -> bool:
        """change(doc) under the file's own lock; its answer True writes the doc back. OSError when it stays locked."""
        with filestate.locked(path):
            seen = os.stat(path).st_mtime if os.path.exists(path) else 0
            d = filestate.load(path, EMPTY, strict=True)
            d = {"holds": d.get("holds", []), "queue": d.get("queue", [])}
            ok = change(d)
            if ok:
                if seen != self.mine.get(path):
                    self.others[path] = max(seen, self.others.get(path, 0))
                if not filestate.save(path, d):
                    raise OSError(f"could not write {path}")
                self.mine[path] = os.stat(path).st_mtime
            return ok

    def take(self, hold: dict, capacity: int) -> list | None:
        """Put `hold` into every file in use, if nobody else there holds the resource or asked for it earlier. All of them or
        none (None). The answer, which files these are, is what give() needs."""
        done: list = []

        def put(d: dict) -> bool:
            theirs = [e for e in alive([h for h in d["holds"] if h.get("by") != MARK and h["resource"] == hold["resource"]])]
            waits = [q for q in alive([q for q in d["queue"] if q["resource"] == hold["resource"]])
                     if q["since"] < hold["since"] and (q.get("job") or time.time() - q.get("seen", 0) < SILENT)]
            ours = sum(h["units"] for h in d["holds"] if h.get("by") == MARK and h["resource"] == hold["resource"]
                       and h.get("key") != hold["key"])
            if waits or sum(h["units"] for h in theirs) + ours + hold["units"] > capacity:
                return False
            d["holds"] = [h for h in d["holds"] if h.get("key") != hold["key"] or h.get("by") != MARK] + [{
                "resource": hold["resource"], "session": "q" + hold["key"][:11], "units": hold["units"], "by": MARK,
                "purpose": f"{hold['session'][:12]}: {hold.get('purpose') or '-'}", "since": time.time(),
                "expires": time.time() + 7 * 24 * 3600, "key": hold["key"]}]
            return True
        try:
            for p in self.in_use():
                if not self._change(p, put):
                    raise BlockingIOError(p)
                done.append(p)
            return done
        except OSError:
            self.give(hold["key"], done)
            return None

    def give(self, key: str, paths: list) -> bool:
        """Take the hold out again. False when a file stayed locked: ask again later."""
        def drop(d: dict) -> bool:
            n = len(d["holds"])
            d["holds"] = [h for h in d["holds"] if h.get("by") != MARK or h.get("key") != key]
            return len(d["holds"]) != n
        ok = True
        for p in paths:
            try:
                self._change(p, drop)
            except OSError:
                ok = False
        return ok

    def tidy(self, keys: set) -> None:
        """At the start of a server: what an earlier one left in the files and no longer holds goes."""
        def drop(d: dict) -> bool:
            n = len(d["holds"])
            d["holds"] = [h for h in d["holds"] if h.get("by") != MARK or h.get("key") in keys]
            return len(d["holds"]) != n
        for p in self.in_use():
            try:
                self._change(p, drop)
            except OSError:
                pass

    def entries(self, fresh: float = 3.0, patience: float = 10.0) -> dict:
        """Who else holds or waits in the files, at most `fresh` seconds old. A file that stays locked for `patience`
        seconds is answered from the last look at it."""
        out: dict = {"holds": [], "queue": []}
        for p in self.in_use():
            at, d = self.cache.get(p, (0.0, None))
            if d is None or time.time() - at > fresh:
                try:
                    with filestate.locked(p, patience):
                        d = filestate.load(p, EMPTY, strict=True)
                    self.cache[p] = (time.time(), d)
                except OSError:
                    if d is None:
                        continue
            out["holds"] += alive([h for h in d.get("holds", []) if h.get("by") != MARK])
            out["queue"] += alive(d.get("queue", []))
        return out

    def adopt(self, session: str, resource: str, same) -> dict:
        """What a session has in the files, now that it asks the server: taken out there. Its oldest "since", and its hold.
        On 2026-12-24 a script asked with the old code and then with the new one, and waited behind itself."""
        found: dict = {"since": None, "hold": None}

        def move(d: dict) -> bool:
            def its(e):
                return e.get("by") != MARK and not e.get("job") and e["resource"] == resource and same(e["session"], session)
            q, h = alive([e for e in d["queue"] if its(e)]), alive([e for e in d["holds"] if its(e)])
            for e in q:
                found["since"] = min(e["since"], found["since"] or e["since"])
            found["hold"] = found["hold"] or (h[0] if h else None)
            n = len(d["queue"]) + len(d["holds"])
            d["queue"], d["holds"] = [e for e in d["queue"] if not its(e)], [e for e in d["holds"] if not its(e)]
            return len(d["queue"]) + len(d["holds"]) != n
        for p in self.in_use():
            self._change(p, move)
        self.cache.clear()
        return found

    def drop_session(self, session: str, resource: str) -> dict:
        """resource_release of something a session took with the old code."""
        gone: dict = {"released": [], "left_queue": []}

        def drop(d: dict) -> bool:
            def match(e):
                return e.get("by") != MARK and not e.get("job") and same_session(e["session"], session) and (
                    not resource or e["resource"] == resource)
            gone["released"] += [h["resource"] for h in d["holds"] if match(h)]
            gone["left_queue"] += [q["resource"] for q in d["queue"] if match(q)]
            n = len(d["holds"]) + len(d["queue"])
            d["holds"], d["queue"] = [h for h in d["holds"] if not match(h)], [q for q in d["queue"] if not match(q)]
            return len(d["holds"]) + len(d["queue"]) != n
        for p in self.in_use():
            try:
                self._change(p, drop)
            except OSError:
                pass
        self.cache.clear()
        return gone
