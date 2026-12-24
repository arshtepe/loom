"""The queue server: one process per computer that owns the locks on shared resources and the line of jobs for them.

    python3 mcp_server.py --shared        (nobody types this: queue_client.py starts it when somebody needs it)

It works the way a Redis lock does. All state is in memory and every request runs alone (one mutex), so there is nothing
to race for. A grant belongs to a token only its owner has: no other token releases or renews it. A session's lock ends by
itself (ttl); a job's lasts as long as its process, or the command it started, runs. Each grant has a number that only
ever goes up ("fence"), so whatever a job writes can be told from what a later holder wrote.

A waiting job keeps a connection open and is told when it is its turn; a connection that ends takes its place with it.
What is granted is in queue-state.json before the job hears of it, and the line shortly after it changed. So a server that
is killed, updated or replaced continues where the last one stopped: running jobs do not notice, and those who waited have
their place kept for as long as they live and a little while to come back.
Without jobs, locks and callers it ends after ten minutes."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import select
import signal
import socket
import threading
import time

from loom import filestate, procs, queue_client as qc, resources
from loom.old_lines import OldLines

IDLE = float(os.environ.get("LOOM_QUEUE_IDLE", "600"))
GRACE = float(os.environ.get("LOOM_QUEUE_GRACE", "6"))         # after an unreadable state file: time for jobs to report
WORD_EVERY = 20.0                                              # everybody connected hears something this often
BACK_WITHIN = float(os.environ.get("LOOM_QUEUE_BACK_WITHIN", "45"))      # a place without a connection waits this long
LINE_MAX = 64 * 1024
PLACE_TTL = resources.QUEUE_TTL
ANSWER_WITHIN = float(os.environ.get("LOOM_QUEUE_ANSWER_WITHIN", "90"))  # who asks now and then, when it is their turn


class Conn:
    def __init__(self, sock: socket.socket):
        self.sock, self.mu, self.told = sock, threading.Lock(), time.monotonic()
        self.poll = None
        if hasattr(select, "poll"):                            # select() cannot take a file number over 1023
            self.poll = select.poll()
            self.poll.register(sock, select.POLLOUT)

    def say(self, m: dict) -> bool:
        """Never waits: somebody who has stopped reading is cut off, and comes back if it still lives."""
        try:
            with self.mu:
                free = self.poll.poll(0) if self.poll else select.select([], [self.sock], [], 0)[1]
                if not free:
                    raise OSError("not reading")
                self.sock.sendall(json.dumps(m).encode() + b"\n")
                self.told = time.monotonic()
            return True
        except (OSError, ValueError):
            self.end()
            return False

    def end(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class Server:
    def __init__(self) -> None:
        self.mu = threading.RLock()
        self.wake = threading.Condition(self.mu)
        self.granting = threading.Lock()                       # held while deciding a grant that needs the old files
        self.old_mu = threading.Lock()
        self.dirty, self.stopping = True, False
        self.holds: list = []
        self.line: list = []
        self.conns: set = set()
        self.fence, self.seq = 0, 0
        self.seen_old: dict = {"holds": [], "queue": []}       # the old files as last read, for status()
        self.unmirror: list = []                               # (token, files): holds that ended, still in the old files
        self.line_saved = 0.0
        self.line_new = False
        self.not_before: dict = {}
        self.used = time.monotonic()
        self.no_grants_until = 0.0
        self.token = secrets.token_hex(24)
        self.state = qc.path("queue-state.json")
        self.old = OldLines([p for p in os.environ.get("LOOM_OLD_QUEUE_FILES", "").split(os.pathsep) if p] or
                            [qc.path("resources.json"), qc.path("resource-queue.json")])

    # ---- what survives the process
    def load(self) -> None:
        try:
            with open(self.state, encoding="utf-8") as fh:
                d = json.load(fh)
            self.holds = [dict(h, conn=None) for h in d["holds"]]
            self.fence, self.old.others = int(d["fence"]), dict(d.get("others") or {})
            self.unmirror = [tuple(x) for x in d.get("unmirror", [])]
            self.line = [dict(w, conn=None, told=None, seq=i, left=time.monotonic()) for i, w in enumerate(d.get("line", []))]
            self.seq = len(self.line)
            if d.get("open"):                                  # it was killed: whoever joined last is not in the file yet
                self.no_grants_until = time.monotonic() + min(2.0, GRACE)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            # who holds what is only known to the jobs now: they report within seconds, and nobody gets anything before
            self.fence = int(time.time())
            self.no_grants_until = time.monotonic() + GRACE
            qc.note(f"the state could not be read ({type(e).__name__}: {e}); no grants for {GRACE:.0f} s")

    def save(self, last: bool = False) -> None:
        d = {"fence": self.fence, "others": self.old.others, "unmirror": self.unmirror, "open": not last,
             "holds": [{k: v for k, v in h.items() if k != "conn"} for h in self.holds],
             "line": [{k: v for k, v in w.items() if k not in ("conn", "told", "left")} for w in self.line]}
        self.line_new, self.line_saved = False, time.monotonic()
        if not filestate.save(self.state, d):
            self.line_new = True
            raise OSError(f"could not write {self.state}")

    # ---- the rules
    def _first(self, resource: str) -> list:
        return sorted((w for w in self.line if w["resource"] == resource), key=lambda w: (w["since"], w["seq"]))

    def _ready(self, resource: str) -> list:
        """The line without those who have to ask for their turn and have not asked for a while. They keep their place and
        come first when they do; until then a free resource does not stand still for them."""
        return [w for w in self._first(resource) if w.get("stay") or time.time() - w["seen"] < ANSWER_WITHIN]

    def _free(self, resource: str, without: dict | None = None) -> int:
        return resources.spec(resource)["capacity"] - sum(
            h["units"] for h in self.holds if h["resource"] == resource and h is not without)

    def _own(self, session: str, resource: str, key: str | None) -> dict | None:
        """A session's own lock, or a job's."""
        return next((h for h in self.holds if h["resource"] == resource and (
            h["key"] == key if key else not h.get("proc") and resources.same_holder(h["session"], session))), None)

    def _covered(self, session: str, resource: str, units: int) -> bool:
        """A job of a session that took the resource itself runs under that hold: it would wait for itself."""
        def its(h):
            return h["resource"] == resource and not h.get("proc") and h["units"] >= units and \
                resources.same_holder(h["session"], session)
        with self.mu:
            if any(its(h) for h in self.holds):
                return True
        with self.old_mu:
            return any(its(h) for h in self.old.entries()["holds"]) if self.old.in_use() else False

    def _grant(self, w: dict, ttl: float | None) -> dict:
        """Enter the hold and write it down; only then anybody hears of it."""
        self.fence += 1
        h = {"resource": w["resource"], "session": w["session"], "units": w["units"], "purpose": w.get("purpose") or None,
             "since": time.time(), "expires": None if w.get("proc") else time.time() + (ttl or resources.DEFAULT_TTL),
             "key": w["key"], "proc": w.get("proc"), "child": None, "fence": self.fence, "old": w.get("old") or [],
             "conn": w.get("conn")}
        self.holds.append(h)
        try:
            self.save()
        except OSError:
            self.holds.remove(h)
            raise
        return h

    def _give_old(self) -> bool:
        """Take what has ended out of the old files. False while one of them stays locked."""
        with self.old_mu:
            while self.unmirror:
                if not self.old.give(*self.unmirror[0]):
                    return False
                self.unmirror.pop(0)
        return True

    def _take_old(self, w: dict) -> bool:
        if not self._give_old():
            return False
        with self.old_mu:
            files = self.old.take(w, resources.spec(w["resource"])["capacity"]) if self.old.in_use() else []
        w["old"] = files or []
        return files is not None

    def _not_taken(self, w: dict) -> None:
        if w.get("old"):
            self.unmirror.append((w["key"], w.pop("old")))

    def _let_go(self, h: dict, why: str) -> None:
        self.holds.remove(h)
        if h.get("old"):
            self.unmirror.append((h["key"], h["old"]))
        qc.note(f"{h['resource']}: {h['session'][:12]} {why} after {time.time() - h['since']:.0f} s")
        self.save_soon()

    def save_soon(self) -> None:
        try:
            self.save()
        except OSError as e:
            qc.note(f"{e}: a hold that ended is still in the file; its process is gone, so it does not count")
        self.poke()

    def poke(self) -> None:
        with self.mu:
            self.dirty = True
            self.wake.notify_all()

    # ---- requests
    def do(self, conn: Conn, m: dict) -> dict | None:
        self.used = time.monotonic()
        op = m.get("op")
        fn = getattr(self, f"op_{op}", None) if isinstance(op, str) and op.isidentifier() else None
        if not fn:
            return {"error": f"unknown request {op!r}"}
        try:
            return fn(conn, m)
        except (KeyError, TypeError, ValueError) as e:
            return {"error": f"bad request: {type(e).__name__}: {e}"}
        except OSError as e:
            return {"error": str(e), "again": True}

    @staticmethod
    def _asked(m: dict) -> dict:
        session, resource, units = resources.clean(m["session"], m["resource"], m.get("units", 1))
        if not session or not resource:
            raise ValueError("session and resource are required")
        return {"session": session, "resource": resource, "units": units, "purpose": str(m.get("purpose") or "")[:300]}

    def op_ping(self, conn, m):
        return {"ok": True}

    def op_join(self, conn: Conn, m: dict) -> dict | None:
        """A job gets in line and stays connected. It hears "granted" or, once that was tried, "waiting"."""
        w = self._asked(m)
        w.update(key=str(m["key"]), proc=[int(m["proc"][0]), str(m["proc"][1])], since=float(m["since"]), conn=conn, stay=True,
                 told=None, seen=time.time())
        cap = resources.spec(w["resource"])["capacity"]
        if w["units"] > cap:
            return {"event": "error", "error": f"{w['resource']} has capacity {cap}; {w['units']} units can never be granted"}
        with self.mu:
            mine = self._own("", w["resource"], w["key"])
            if mine:                                           # it was granted and the answer got lost with the last server
                mine["conn"] = conn
                return {"event": "granted", "token": mine["key"], "fence": mine["fence"]}
        if self._covered(w["session"], w["resource"], w["units"]):
            return {"event": "granted", "covered": True}
        with self.mu:
            self.seq += 1
            w["seq"] = self.seq
            self.line = [x for x in self.line if x["key"] != w["key"]] + [w]
            self.line_new = True
        self.poke()
        return None

    def op_attach(self, conn: Conn, m: dict) -> dict | None:
        """A running job is back after its connection broke. If its hold was lost with a broken file, it still runs."""
        with self.mu:
            h = self._own("", str(m["resource"]), str(m["key"]))
            if not h:
                w = self._asked(m)
                h = dict(w, since=float(m["since"]), expires=None, key=str(m["key"]), fence=int(m.get("fence") or 0), proc=m["proc"])
                self.fence = max(self.fence, h["fence"])
                self.holds.append(h)
                qc.note(f"{h['resource']}: {h['session'][:12]} runs and was not in the file: entered again")
            h.update(conn=conn, child=m.get("child") or h.get("child"))
            self.save_soon()
        return None

    def op_child(self, conn: Conn, m: dict) -> None:
        with self.mu:
            for h in self.holds:
                if h["key"] == m["key"]:
                    h["child"] = m["child"]
                    self.save_soon()

    def op_ask(self, conn: Conn, m: dict) -> dict:
        """acquire() without waiting: a session's lock (SET key token NX PX ttl), or a script that asks again by itself."""
        a, key, ttl = self._asked(m), m.get("key"), float(m.get("ttl") or resources.DEFAULT_TTL)
        res, units, cap = a["resource"], a["units"], resources.spec(a["resource"])["capacity"]
        if units > cap:
            return {"granted": False, "error": f"{res} has capacity {cap}; {units} units can never be granted", **self._row(res)}

        def mine_in_line():
            return next((w for w in self.line if w["resource"] == res and not w.get("stay") and (
                w["key"] == key if key else not w.get("proc") and resources.same_holder(w["session"], a["session"]))), None)

        def may() -> bool:
            me = mine_in_line()
            ahead = [w for w in self._ready(res) if w is not me and w["since"] < (me["since"] if me else since)]
            return units + sum(w["units"] for w in ahead) <= self._free(res) and time.monotonic() >= self.no_grants_until
        while time.monotonic() < self.no_grants_until:         # just started after a crash: the answer is known soon
            time.sleep(0.05)
        if key and self._covered(a["session"], res, units) and not self._own("", res, key):
            return {"granted": True, "covered": True, "renewed": False, "expires_in_min": round(ttl / 60), **self._row(res)}
        since, had = float(m.get("since") or time.time()), None
        if not key:
            with self.old_mu:
                was = self.old.adopt(a["session"], res, resources.same_holder) if self.old.in_use() else {"since": None, "hold": None}
            had = was["hold"]
            if was["since"] is not None or had:
                since = min(x for x in (since, was["since"], had and had["since"]) if x is not None)
                qc.note(f"{res}: {a['session'][:12]} brought its {'hold' if had else 'place'} from the old file")
                self.seen_old = {k: [e for e in v if e.get("job") or e["resource"] != res or not resources.same_holder(
                    e["session"], a["session"])] for k, v in self.seen_old.items()}
        with self.granting:
            with self.mu:
                me = mine_in_line()
                if me and since < me["since"]:
                    me["since"], self.line_new = since, True
                own = self._own(a["session"], res, key)
                if own and units <= self._free(res, own):
                    was = dict(own)
                    own.update(units=units, purpose=a["purpose"] or own.get("purpose"),
                               expires=None if own.get("proc") else time.time() + ttl)
                    try:
                        self.save()
                    except OSError:
                        own.update(was)
                        raise
                    return {"granted": True, "renewed": True, "token": own["key"], "fence": own["fence"],
                            "expires_in_min": round(ttl / 60), **self._row(res)}
                can = not own and (may() or bool(had) and units <= self._free(res))
            w = dict(a, key=key or "s" + secrets.token_hex(8), proc=m.get("proc") if key else None, since=me["since"] if me else since)
            # what it had it keeps, also when an old file is locked just now
            if can and (self._take_old(w) or had):
                with self.mu:
                    if may() or had and units <= self._free(res):
                        h = self._grant(w, ttl)
                        me = mine_in_line()
                        self.line = [x for x in self.line if x is not me]
                        qc.note(f"{res}: {a['session'][:12]} got it ({h['fence']})")
                        return {"granted": True, "renewed": bool(had), "token": h["key"], "fence": h["fence"],
                                "expires_in_min": round(ttl / 60), **self._row(res)}
                    self._not_taken(w)
        with self.mu:
            position = None
            if m.get("queue", True):
                me = mine_in_line()
                if me:
                    me.update(seen=time.time(), units=units, purpose=a["purpose"] or me.get("purpose"))
                else:
                    self.seq += 1
                    me = dict(w, seq=self.seq, seen=time.time(), conn=None)
                    self.line.append(me)
                    self.line_new = True
                position = self._first(res).index(me) + 1
        self.poke()
        return {"granted": False, "position": position, **self._row(res)}

    def op_release(self, conn: Conn, m: dict) -> dict:
        """With a token: exactly that lock or place, and nothing when it is somebody else's or over already. With a
        session: what it took itself; a job of it that still runs keeps its own ("running")."""
        key, name = m.get("key"), (m.get("resource") or "").strip().lower()
        out: dict = {"released": [], "left_queue": [], "running": []}
        if key:
            with self.mu:
                for h in [h for h in self.holds if h["key"] == key]:
                    out["released"].append(h["resource"])
                    self._let_go(h, "gave it back")
                out["left_queue"] = [w["resource"] for w in self.line if w["key"] == key]
                self.line = [w for w in self.line if w["key"] != key]
                self.line_new = self.line_new or bool(out["left_queue"])
            self.poke()
            return out
        session = str(m["session"])
        whole = not name and resources.PLAIN.fullmatch(session.strip().lower())

        def match(e: dict) -> bool:
            if name and e["resource"] != name:
                return False
            # a session that gives back everything means its named ones too; a named one means only itself
            return resources.same_holder(e["session"], session) or bool(whole) and e["session"][:8].lower() == session.strip()[:8].lower()
        with self.mu:
            out["running"] = sorted({e["resource"] for e in self.holds + self.line if e.get("proc") and match(e)})
            for h in [h for h in self.holds if not h.get("proc") and match(h)]:
                out["released"].append(h["resource"])
                self._let_go(h, "gave it back")
            out["left_queue"] = [w["resource"] for w in self.line if not w.get("proc") and match(w)]
            self.line = [w for w in self.line if w.get("proc") or not match(w)]
        with self.old_mu:
            if self.old.in_use():
                was = self.old.drop_session(session, name)
                self.seen_old = {k: [e for e in v if e.get("job") or not match(e)] for k, v in self.seen_old.items()}
                out["released"] += was["released"]
                out["left_queue"] += was["left_queue"]
        self.poke()
        return out

    def op_status(self, conn: Conn, m: dict) -> dict:
        """Never waits for the old files: hooks ask this before a session's every step, and an old file can stay locked for
        many seconds (12 were seen on 2026-12-24). read_old() keeps seen_old fresh."""
        was = self.seen_old
        with self.mu:
            st = {"holds": was["holds"] + [h for h in self.holds], "queue": was["queue"] + self.line}
            return {"rows": resources.rows(st, m.get("resource")), "pid": os.getpid()}

    def op_retire(self, conn: Conn, m: dict) -> dict:
        """A newer loom is here. It starts its own server once this one is gone."""
        if int(m.get("build") or 0) > qc.BUILD:
            qc.note(f"replaced by build {m['build']}")
            threading.Thread(target=self.stop, daemon=True).start()
        return {"ok": True}

    def op_clear(self, conn: Conn, m: dict) -> dict:
        if not os.environ.get("LOOM_QUEUE_TESTS"):
            return {"error": "only in tests"}
        with self.mu:
            self.holds, self.line = [], []
            self.save()
        return {"ok": True}

    def _row(self, resource: str, most: int = 10) -> dict:
        """One resource for an answer: everybody who holds it, the first few who wait."""
        with self.mu:
            r = resources.view(resource, time.time(), {"holds": self.holds, "queue": self.line})
        return dict(r, queue=r["queue"][:most], waiting=len(r["queue"]))

    # ---- the keeper: grants, and looks after everybody
    def grants(self) -> None:
        with self.granting:
            for res in {w["resource"] for w in list(self.line)}:
                while True:
                    with self.mu:
                        w = next(iter(self._ready(res)), None)
                        if not w or not w.get("stay") or not w["conn"] or w["units"] > self._free(res) or \
                                time.monotonic() < max(self.no_grants_until, self.not_before.get(res, 0)):
                            break
                    if not self._take_old(w):
                        self.not_before[res] = time.monotonic() + 3
                        break
                    with self.mu:
                        first = next(iter(self._ready(res)), None)
                        if first is not w or w["units"] > self._free(res):
                            self._not_taken(w)
                            continue
                        try:
                            h = self._grant(w, None)
                        except OSError as e:
                            qc.note(f"{e}: {res} not granted, trying again")
                            self._not_taken(w)
                            self.not_before[res] = time.monotonic() + 1
                            break
                        self.line.remove(w)
                        qc.note(f"{res}: {w['session'][:12]} got it ({h['fence']}) after {time.time() - w['since']:.0f} s")
                        w["conn"].say({"event": "granted", "token": h["key"], "fence": h["fence"]})
            self._give_old()

    def places(self) -> None:
        """Tell the ones in line where they are: at once when they are new or near the front, else now and then."""
        now = time.monotonic()
        with self.mu:
            for res in {w["resource"] for w in self.line}:
                for i, w in enumerate(self._first(res), 1):
                    if w.get("stay") and w["conn"] and w["told"] != i and (w["told"] is None or i <= 3 or now - w["conn"].told > WORD_EVERY / 2):
                        new, w["told"] = w["told"] is None, i
                        w["conn"].say({"event": "waiting", "position": i, **(self._row(res) if new or i == 1 else {})})
            for c in [c for c in self.conns if now - c.told > WORD_EVERY]:
                c.say({"event": "here"})

    def look_after(self) -> None:
        """Whoever has no connection is looked for by its process; what has run out ends."""
        now = time.time()
        with self.mu:
            for h in [h for h in self.holds if h["expires"] and h["expires"] <= now]:
                self._let_go(h, "had it until its time was up,")
            alone = [h for h in self.holds if h.get("proc") and not h.get("conn")]
            asking = [w for w in self.line if not w.get("conn")]
        there = procs.born([p[0] for e in alone + asking for p in (e.get("proc"), e.get("child")) if p]) if alone or asking else {}

        def gone(e: dict) -> bool:
            mine = [p for p in (e.get("proc"), e.get("child")) if p]
            return not any(procs.running(p, there) for p in mine) and not (
                "fence" in e and procs.left_behind({p[0]: p[1] for p in mine}))
        dead = [e["key"] for e in alone if gone(e)]
        left = [w["key"] for w in asking if (gone(w) if w.get("proc") else now - w["seen"] > PLACE_TTL)
                or w.get("stay") and time.monotonic() - w["left"] > BACK_WITHIN]
        if dead or left:
            with self.mu:
                for h in [h for h in self.holds if h["key"] in dead and not h.get("conn")]:
                    self._let_go(h, "is gone,")
                self.line = [w for w in self.line if w["key"] not in left or w.get("conn")]
                self.line_new = True

    def keep(self) -> None:
        looked, complained = 0.0, -60.0
        while not self.stopping:
            with self.mu:
                if not self.dirty:
                    self.wake.wait(0.5)
                self.dirty = False
            try:
                if time.monotonic() - looked >= 0.5:
                    looked = time.monotonic()
                    self.look_after()
                self.grants()
                self.places()
                with self.mu:
                    if self.line_new and time.monotonic() - self.line_saved > 0.5:
                        try:
                            self.save()
                        except OSError as e:                   # the line is in memory too: only a crash would lose it
                            if time.monotonic() - complained > 60:
                                complained = time.monotonic()
                                qc.note(f"{e}: the line is not saved, trying again")
            except Exception as e:  # noqa: BLE001  the keeper never ends: without it nobody gets a turn
                qc.note(f"keeper: {type(e).__name__}: {e}")
                time.sleep(0.5)
            with self.mu:
                if self.holds or self.line or self.conns:
                    self.used = time.monotonic()
            if time.monotonic() - self.used > IDLE:
                qc.note("nobody needs me: ending")
                self.stop()

    def read_old(self) -> None:
        while not self.stopping:
            time.sleep(2)
            try:
                with self.old_mu:
                    self.seen_old = self.old.entries(1.5) if self.old.in_use() else {"holds": [], "queue": []}
            except Exception as e:  # noqa: BLE001  shown to people only; who gets what does not depend on it
                qc.note(f"old files: {type(e).__name__}: {e}")
                time.sleep(10)

    # ---- connections
    def serve(self, sock: socket.socket) -> None:
        conn, buf, known = Conn(sock), b"", False
        try:
            sock.settimeout(10)
            while True:
                while b"\n" not in buf:
                    chunk = sock.recv(65536)
                    if not chunk or len(buf) > LINE_MAX:
                        return
                    buf += chunk
                line, buf = buf.split(b"\n", 1)
                try:
                    m = json.loads(line)
                except ValueError:
                    return
                if not isinstance(m, dict):
                    return
                if not known:
                    if m.get("op") != "hello" or not hmac.compare_digest(str(m.get("token")).encode(), self.token.encode()):
                        conn.say({"error": "who are you?"})
                        return
                    known = True
                    sock.settimeout(None)
                    with self.mu:
                        self.conns.add(conn)
                    conn.say({"ok": True, "build": qc.BUILD, "pid": os.getpid()})
                    continue
                r = self.do(conn, m)
                if r is not None:
                    conn.say(r)
        except (OSError, RecursionError):
            pass
        finally:
            with self.mu:
                self.conns.discard(conn)
                for w in self.line:                            # its process is looked for now, and may come back
                    if w.get("conn") is conn:
                        w.update(conn=None, left=time.monotonic())
                for h in self.holds:
                    if h.get("conn") is conn:
                        h["conn"] = None
            sock.close()
            self.poke()

    def listen(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(512)
        return s

    def stop(self) -> None:
        with self.mu:
            if self.stopping:
                return
            self.stopping = True
            try:
                self.save(last=True)
            except OSError:
                pass
            for c in list(self.conns):
                c.end()
        try:
            os.unlink(self.where)
        except OSError:
            pass
        qc.note("ended")
        os._exit(0)

    def run(self) -> int:
        lock = qc._try_lock("queue-server.lock")
        if not lock:
            return 0                                           # there is one
        if os.name != "nt":
            import resource as limits                          # macOS starts programs with 256 open files
            soft, hard = limits.getrlimit(limits.RLIMIT_NOFILE)
            want = 10240 if hard == limits.RLIM_INFINITY else min(10240, hard)
            if soft < want:
                limits.setrlimit(limits.RLIMIT_NOFILE, (want, hard))
            signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=self.stop, daemon=True).start())
        self.load()
        with self.old_mu:
            self.old.tidy({h["key"] for h in self.holds})
            self.seen_old = self.old.entries() if self.old.in_use() else self.seen_old
        threading.stack_size(512 * 1024)
        s = self.listen()
        me = procs.myself()
        for n in os.listdir(qc.FOLDER):
            if n.startswith("queue-server-") and n.endswith(".json"):
                try:
                    os.unlink(os.path.join(qc.FOLDER, n))
                except OSError:
                    pass
        self.where = qc.path(f"queue-server-{int(time.time() * 1000):014d}-{me[0]}.json")
        if not filestate.save(self.where, {"port": s.getsockname()[1], "token": self.token, "pid": me[0], "born": me[1],
                                           "build": qc.BUILD}):
            qc.note(f"could not write {self.where}")
            return 1
        with self.mu:
            try:
                self.save()
            except OSError as e:
                qc.note(str(e))
        qc.note(f"started, build {qc.BUILD}, port {s.getsockname()[1]}, {len(self.holds)} holds taken over")
        threading.Thread(target=self.keep, daemon=True).start()
        threading.Thread(target=self.read_old, daemon=True).start()
        while not self.stopping:
            try:
                c, _ = s.accept()
            except OSError as e:                               # a caller that hung up before it was let in
                if self.stopping:
                    break
                qc.note(f"accept: {type(e).__name__}: {e}")
                time.sleep(0.02)
                if s.fileno() == -1:
                    s = self.listen()
                    filestate.save(self.where, {"port": s.getsockname()[1], "token": self.token, "pid": me[0], "born": me[1],
                                                "build": qc.BUILD})
                continue
            try:
                threading.Thread(target=self.serve, args=(c,), daemon=True).start()
            except RuntimeError as e:                          # no more threads: the caller tries again
                qc.note(f"no thread for a caller: {e}")
                c.close()
        time.sleep(5)
        return 0


def main() -> int:
    try:
        return Server().run()
    except Exception as e:  # noqa: BLE001  nobody sees this process's stderr
        qc.note(f"died: {type(e).__name__}: {e}")
        raise

