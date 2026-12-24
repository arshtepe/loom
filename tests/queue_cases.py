"""The job queue with real processes: every way it has gone wrong, or could. Each job's command takes a lock of its own
while it works, so two jobs inside at once are seen from the inside, whatever the queue believes."""
from __future__ import annotations

import json
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from support import LOOM

from loom import filestate, procs, queue_client as qc, resources

TOOL = os.path.join(LOOM, "tools", "resource.py")
SLOW = float(os.environ.get("LOOM_TEST_PATIENCE", "1"))       # more on a busy machine
INSIDE = r'''
import os, subprocess, sys, time
d, name, secs = sys.argv[1], sys.argv[2], sys.argv[3]
def say(what):
    with open(os.path.join(d, "log"), "a") as fh:
        fh.write(f"{time.time():.3f} {name} {what}\n")
if len(sys.argv) > 4:                                  # work in a grandchild, as `bash script.sh` does
    sys.exit(subprocess.run([sys.executable, *sys.argv[:4]]).returncode)
fh = open(os.path.join(d, "inside"), "a+")
try:
    if os.name == "nt":
        import msvcrt; fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl; fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    say("TWO-AT-ONCE")
say("start")
while secs == "told" and not os.path.exists(os.path.join(d, "go")):       # works until the test says so
    time.sleep(0.05)
time.sleep(0 if secs == "told" else float(secs)); say("end")
'''


class Queue(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="loomqueue-")
        self.state = os.path.join(self.d, "queue-state.json")
        self.old = os.path.join(self.d, "resources.json")            # the file of loom until 2026-12-23
        self.inside = os.path.join(self.d, "inside.py")
        with open(self.inside, "w", encoding="utf-8") as fh:
            fh.write(INSIDE)
        self.env = dict(os.environ, LOOM_QUEUE_DIR=self.d, LOOM_QUEUE_IDLE="30", LOOM_QUEUE_TESTS="1", LOOM_QUEUE_GRACE="3")
        self.env.pop("LOOM_HOLDING", None)
        for patch in (mock.patch.object(qc, "FOLDER", self.d), mock.patch.dict(os.environ, self.env)):
            patch.start()
            self.addCleanup(patch.stop)
        self.all: list = []
        if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:           # started with & : the jobs would inherit that
            signal.signal(signal.SIGINT, signal.default_int_handler)

    def tearDown(self):
        for h in self.saved():
            for pid in [h["child"][0]] if h.get("child") and procs.born([h["child"][0]]) else []:
                self.kill_pid(pid)
        for p in self.all:
            if p.poll() is None:
                p.kill()
            p.communicate()
        self.kill_server()
        self.assertNotIn("TWO-AT-ONCE", self.log())
        self.assertNotIn("keeper:", self.server_log())
        self.assertNotIn("died:", self.server_log())

    def saved(self) -> list:
        try:
            with open(self.state, encoding="utf-8") as fh:
                return json.load(fh)["holds"]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def server_log(self) -> str:
        try:
            with open(os.path.join(self.d, "queue-server.log"), encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return ""

    def kill_server(self) -> int:
        """End it the hard way. The pid it had, 0 when there was none."""
        a = qc.address()
        if a and procs.running([a["pid"], a["born"]], procs.born([a["pid"]])):
            self.kill_pid(a["pid"])
            return a["pid"]
        return 0

    def job(self, session, name, secs=0.5, *args, resource="gpu", deep=False, command=None):
        cmd = command or [sys.executable, self.inside, self.d, name, str(secs)] + (["deep"] if deep else [])
        p = subprocess.Popen([sys.executable, TOOL, "run", resource, "--session", session, "--purpose", name, "--wait", "120",
                              *args, "--", *cmd], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             encoding="utf-8", errors="replace")
        self.all.append(p)
        return p

    def log(self) -> str:
        try:
            with open(os.path.join(self.d, "log"), encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return ""

    def until(self, what, seconds=20, why=""):
        end = time.time() + seconds * SLOW
        while time.time() < end:
            if what():
                return
            time.sleep(0.05)
        self.fail(f"not within {seconds * SLOW:.0f} s: {why}\n{self.log()}\n{resources.status()}\n{self.server_log()[-3000:]}")

    def at(self, name, what) -> float:
        return next((float(x.split()[0]) for x in self.log().splitlines() if x.split()[1:] == [name, what]), 0.0)

    def started(self, name):
        self.until(lambda: self.at(name, "start"), why=f"{name} starts")

    def waiting(self, n, resource="gpu"):
        self.until(lambda: len(resources.status(resource)[0]["queue"]) == n, why=f"{n} waiting")

    def go(self):
        """Let the job that works until told finish."""
        with open(os.path.join(self.d, "go"), "w", encoding="utf-8"):
            pass

    def kill(self, p):
        p.kill()
        p.wait()

    def command_pid(self) -> int:
        self.until(lambda: any(h.get("child") for h in self.saved()), why="the command is noted")
        return next(h["child"][0] for h in self.saved() if h.get("child"))

    def kill_pid(self, pid):
        os.kill(pid, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)      # TerminateProcess on Windows

    # ---- order and turns
    def test_the_next_job_starts_right_after_the_one_before(self):
        self.job("aaaaaaaa-1", "one", "told")
        self.started("one")
        self.job("bbbbbbbb-1", "two")
        self.waiting(1)
        self.go()
        self.started("two")
        self.assertLess(self.at("two", "start") - self.at("one", "end"), 4 * SLOW)

    def test_first_come_first_served(self):
        self.job("aaaaaaaa-1", "first", "told")
        self.started("first")
        for i, name in enumerate(("b", "c", "d"), 1):
            self.job(f"{name * 8}-1", name, 0.2)
            self.waiting(i)
        self.go()
        self.until(lambda: self.at("d", "end"), 40, "all done")
        self.assertEqual([x.split()[1] for x in self.log().splitlines() if x.endswith("start")], ["first", "b", "c", "d"])

    def test_two_jobs_of_one_session_take_turns(self):
        """2026-10-09: the second was let in at once, and the first to finish gave the resource back for both."""
        self.job("138e62b6-clip-v2", "v2", "told")
        self.started("v2")
        self.job("138e62b6-clip-v2", "v2-again", 0.2)
        self.job("138e62b6-clip-v3", "v3", 0.2)
        self.waiting(2)
        self.go()
        self.until(lambda: self.at("v2-again", "end") and self.at("v3", "end"), 40, "both had their turn")

    def test_a_named_session_is_not_the_session_it_is_named_after(self):
        """2026-11-23: "23b88e63-gen" was told GRANTED (renewed) over the hold of "23b88e63"."""
        full = "23b88e63-9f2f-4c1a-8d3e-aabbccddeeff"
        self.assertTrue(resources.acquire("23b88e63", "gpu")["granted"])
        self.assertFalse(resources.acquire("23b88e63-gen", "gpu", queue=False)["granted"])
        for same in (full, full[:12], full[:16]):
            self.assertTrue(resources.acquire(same, "gpu").get("renewed"), same)
        resources.release("23b88e63-gen")
        self.assertEqual(len(resources.status("gpu")[0]["holders"]), 1)
        resources.release(full)                                     # session end: everything it had, named or not
        self.assertEqual(resources.status("gpu")[0]["holders"], [])

    def test_a_job_runs_under_the_hold_its_session_took_itself(self):
        resources.acquire("aaaaaaaa-1", "gpu", purpose="mine")
        p = self.job("aaaaaaaa-1", "under", 0.2)
        self.assertEqual(p.wait(30 * SLOW), 0)
        self.assertEqual([h["purpose"] for h in resources.status("gpu")[0]["holders"]], ["mine"], "and leaves it alone")

    def test_a_big_job_is_not_starved_by_small_ones(self):
        """sims has 3 units: 2 are used, a job of 3 waits, and a job of 1 that would fit has to wait behind it."""
        until_told = [sys.executable, "-c", "import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.05)",
                      os.path.join(self.d, "go")]
        self.job("aaaaaaaa-1", "two-units", 0, "--units", "2", resource="sims", command=until_told)
        self.until(lambda: resources.status("sims")[0]["used"] == 2, why="2 units used")
        self.job("bbbbbbbb-1", "big", 0.5, "--units", "3", resource="sims")
        self.waiting(1, "sims")
        self.job("cccccccc-1", "small", 0.2, resource="sims")
        self.waiting(2, "sims")
        self.assertEqual(self.at("small", "start"), 0.0)
        self.go()
        self.started("small")
        self.assertLess(self.at("big", "end"), self.at("small", "start"))

    # ---- somebody dies
    def test_a_killed_job_frees_its_place_at_once(self):
        """Before: a hold stayed for up to an hour, a place in the line for a quarter of an hour."""
        p = self.job("aaaaaaaa-1", "killed", 60)
        self.started("killed")
        child = self.command_pid()
        self.job("bbbbbbbb-1", "next")
        self.waiting(1)
        self.kill(p)
        self.kill_pid(child)
        t = time.time()
        self.started("next")
        self.assertLess(self.at("next", "start") - t, 5 * SLOW)

    def test_a_command_that_outlives_its_killed_job_keeps_the_resource(self):
        """2026-11-02: stopping the task ended only resource.py; the render ran on beside the job that came next."""
        p = self.job("aaaaaaaa-1", "orphan", "told")
        self.started("orphan")
        self.command_pid()
        self.job("bbbbbbbb-1", "next")
        self.waiting(1)
        self.kill(p)
        time.sleep(3)
        self.assertEqual(self.at("next", "start"), 0.0, "its command still works")
        self.go()
        self.started("next")
        self.assertTrue(0 < self.at("orphan", "end") <= self.at("next", "start"))

    @unittest.skipUnless(os.name == "nt", "elsewhere an orphan's parent is process 1, so it cannot be traced")
    def test_so_does_a_grandchild_when_job_and_command_are_killed(self):
        p = self.job("aaaaaaaa-1", "deep", "told", deep=True)
        self.started("deep")
        child = self.command_pid()
        self.job("bbbbbbbb-1", "next")
        self.waiting(1)
        self.kill(p)
        self.kill_pid(child)
        time.sleep(3)
        self.assertEqual(self.at("next", "start"), 0.0, "what the command started still works")
        self.go()
        self.started("next")
        self.assertTrue(0 < self.at("deep", "end") <= self.at("next", "start"))

    def test_killed_waiters_do_not_hold_up_the_rest(self):
        self.job("aaaaaaaa-1", "one", "told")
        self.started("one")
        dead = []
        for i, s in enumerate(("bbbbbbbb-1", "cccccccc-1"), 1):
            dead.append(self.job(s, s[0]))
            self.waiting(i)
        self.job("dddddddd-1", "last")
        self.waiting(3)
        for p in dead:
            self.kill(p)
        self.waiting(1)
        self.go()
        self.started("last")
        self.assertLess(self.at("last", "start") - self.at("one", "end"), 5 * SLOW)

    @unittest.skipIf(os.name == "nt", "no Ctrl-C to a single process there")
    def test_ctrl_c_while_waiting_leaves_the_line(self):
        self.job("aaaaaaaa-1", "one", "told")
        self.started("one")
        p = self.job("bbbbbbbb-1", "two")
        self.waiting(1)
        p.send_signal(signal.SIGINT)
        self.assertEqual(p.wait(15 * SLOW), 130)
        self.assertEqual(resources.status("gpu")[0]["queue"], [])

    def test_releasing_the_session_does_not_pull_the_resource_from_under_its_job(self):
        self.job("aaaaaaaa-1", "runs", "told")
        self.started("runs")
        self.assertEqual(resources.release("aaaaaaaa-1")["running"], ["gpu"])
        self.job("bbbbbbbb-1", "next")
        self.waiting(1)
        self.go()
        self.started("next")
        self.assertTrue(0 < self.at("runs", "end") <= self.at("next", "start"))

    # ---- the command itself
    def test_a_wait_that_runs_out_leaves_the_line(self):
        """2026-10-11: gives up with 75, and must not stand in the way after that."""
        self.job("aaaaaaaa-1", "one", "told")
        self.started("one")
        p = self.job("bbbbbbbb-1", "two", 1, "--wait", "1")
        self.assertEqual(p.wait(30 * SLOW), 75)
        self.assertIn("still busy", p.stderr.read())
        self.assertEqual(resources.status("gpu")[0]["queue"], [])

    def test_a_command_that_cannot_start_gives_the_resource_back(self):
        p = self.job("aaaaaaaa-1", "none", command=["no-such-program-anywhere"])
        self.assertEqual(p.wait(30 * SLOW), 127)
        self.assertEqual(resources.status("gpu")[0]["holders"], [])

    def test_any_language_in_the_purpose(self):
        """2026-12-22: Windows read and wrote files in its old code page."""
        p = self.job("aaaaaaaa-1", "x", 0.1, "--purpose", "рендер відео \u201cтест\u201d \U0001F680")
        self.assertEqual(p.wait(30 * SLOW), 0, p.stderr.read() if p.poll() else "")

    def test_a_job_inside_a_job_does_not_wait_for_itself(self):
        inner = [sys.executable, TOOL, "run", "gpu", "--session", "aaaaaaaa-1", "--", sys.executable, "-c", "raise SystemExit(5)"]
        p = self.job("aaaaaaaa-1", "outer", command=inner)
        self.assertEqual(p.wait(30 * SLOW), 5)
        self.assertEqual(resources.status("gpu")[0]["holders"], [])

    # ---- the lock, as Redis has it: a token of its own, an end of its own, a number that only goes up
    def test_only_the_token_gives_a_lock_back(self):
        a = resources.acquire("aaaaaaaa-1", "gpu", ttl_s=60)
        self.assertFalse(resources.acquire("bbbbbbbb-1", "gpu", queue=False)["granted"])
        self.assertEqual(resources.release("bbbbbbbb-1", "gpu", token="somebody-elses")["released"], [])
        self.assertEqual(resources.release("bbbbbbbb-1", "gpu")["released"], [])
        self.assertEqual(len(resources.status("gpu")[0]["holders"]), 1)
        self.assertEqual(resources.release("bbbbbbbb-1", "gpu", token=a["token"])["released"], ["gpu"])
        b = resources.acquire("bbbbbbbb-1", "gpu", ttl_s=60)
        self.assertEqual(resources.release("aaaaaaaa-1", "gpu", token=a["token"])["released"], [], "a token is good once")
        self.assertNotEqual(a["token"], b["token"])
        self.assertGreater(b["fence"], a["fence"])

    def test_a_sessions_lock_ends_by_itself_unless_renewed(self):
        self.assertTrue(resources.acquire("aaaaaaaa-1", "gpu", ttl_s=2)["granted"])
        time.sleep(1.2)
        self.assertTrue(resources.acquire("aaaaaaaa-1", "gpu", ttl_s=2)["renewed"])
        time.sleep(1.2)
        self.assertFalse(resources.acquire("bbbbbbbb-1", "gpu", queue=False)["granted"], "renewed: still held")
        self.until(lambda: resources.acquire("bbbbbbbb-1", "gpu", queue=False)["granted"], 5, "it ran out")

    def test_a_session_that_stops_asking_loses_its_place(self):
        with mock.patch.dict(os.environ, {"LESSONS_RESOURCE_QUEUE_TTL": "2"}):
            a = resources.acquire("aaaaaaaa-1", "gpu", ttl_s=60)
        self.assertEqual(resources.acquire("bbbbbbbb-1", "gpu")["position"], 1)
        self.assertEqual(resources.acquire("cccccccc-1", "gpu")["position"], 2)
        resources.release("aaaaaaaa-1", "gpu", token=a["token"])
        self.assertFalse(resources.acquire("cccccccc-1", "gpu")["granted"], "b is before it")
        self.until(lambda: resources.acquire("cccccccc-1", "gpu")["granted"], 6, "b never came back")

    def test_the_number_goes_up_also_across_servers(self):
        seen = []
        for i in range(4):
            r = resources.acquire(f"{'abcd'[i] * 8}-1", f"r{i}", ttl_s=60)
            seen.append(r["fence"])
            self.kill_server()
        self.assertEqual(seen, sorted(set(seen)))
        p = self.job("eeeeeeee-1", "n", command=[sys.executable, "-c", "import os; print(os.environ['LOOM_FENCE'])"])
        self.assertGreater(int(p.communicate()[0]), seen[-1])

    def test_a_script_that_asks_in_a_loop_owns_its_place_as_long_as_it_lives(self):
        code = ("import sys, time; sys.path.insert(0, sys.argv[1]); from loom import resources as r; j = r.new_job()\n"
                "while not r.acquire('bbbbbbbb-1', 'gpu', job=j)['granted']: print('waits', flush=True); time.sleep(0.2)\n"
                "print('has it', flush=True); time.sleep(60)")
        a = resources.acquire("aaaaaaaa-1", "gpu", ttl_s=60)
        p = subprocess.Popen([sys.executable, "-c", code, LOOM], env=self.env, stdout=subprocess.PIPE, text=True)
        self.all.append(p)
        self.assertEqual(p.stdout.readline().strip(), "waits")
        self.assertEqual(len(resources.status("gpu")[0]["queue"]), 1)
        resources.release("aaaaaaaa-1", "gpu", token=a["token"])
        self.until(lambda: resources.status("gpu")[0]["holders"][:1] and resources.status("gpu")[0]["holders"][0]["session"] ==
                   "bbbbbbbb-1", why="the script has it")
        self.kill(p)
        self.until(lambda: not resources.status("gpu")[0]["holders"], 5, "and it ends with the script")

    # ---- the server goes away
    def test_a_killed_server_changes_nothing(self):
        """Before 2026-12-15 one server did this too, and everything stood still when it was down."""
        self.job("aaaaaaaa-1", "runs", "told")
        self.started("runs")
        self.command_pid()
        for i, name in enumerate(("b", "c", "d"), 1):
            self.job(f"{name * 8}-1", name, 0.2)
            self.waiting(i)
        first = self.kill_server()
        self.waiting(3)
        self.assertNotEqual(qc.address()["pid"], first)
        self.assertEqual(len(resources.status("gpu")[0]["holders"]), 1, "the running job kept what it has")
        self.assertEqual(self.at("b", "start"), 0.0)
        self.kill_server()
        self.go()
        self.until(lambda: self.at("d", "end"), 40, "all done")
        self.assertEqual([x.split()[1] for x in self.log().splitlines() if x.endswith("start")], ["runs", "b", "c", "d"])
        self.assertEqual([p.wait(20 * SLOW) for p in self.all], [0, 0, 0, 0])

    def test_a_job_that_ends_while_there_is_no_server(self):
        p = self.job("aaaaaaaa-1", "runs", 1.5)
        self.started("runs")
        self.kill_server()
        self.assertEqual(p.wait(30 * SLOW), 0)
        self.job("bbbbbbbb-1", "next", 0.1)
        self.started("next")

    def test_job_and_server_killed_together(self):
        p = self.job("aaaaaaaa-1", "killed", 60)
        self.started("killed")
        child = self.command_pid()
        self.kill_server()
        self.kill(p)
        self.kill_pid(child)
        self.job("bbbbbbbb-1", "next", 0.1)
        self.started("next")

    def test_a_frozen_server_is_replaced(self):
        """Its port is open and it answers nobody. Nobody would start another one while it lives."""
        self.job("aaaaaaaa-1", "runs", "told")
        self.started("runs")
        self.command_pid()
        pid = qc.address()["pid"]
        self.freeze(pid)
        env = dict(self.env, LOOM_QUEUE_HELLO_WAIT="1", LOOM_QUEUE_SILENCE="3")
        with mock.patch.object(self, "env", env):
            self.job("bbbbbbbb-1", "next", 0.1)
        self.until(lambda: (qc.address() or {}).get("pid") not in (pid, None), 60, "another server")
        self.waiting(1)
        self.go()
        self.started("next")
        self.assertIn("answers nobody", self.server_log())

    def freeze(self, pid):
        if os.name == "nt":
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x0800, False, pid)          # PROCESS_SUSPEND_RESUME
            ctypes.windll.ntdll.NtSuspendProcess(h)
            ctypes.windll.kernel32.CloseHandle(h)
        else:
            os.kill(pid, signal.SIGSTOP)

    def test_twenty_at_once_start_one_server(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); from loom import queue_client as q; print(q.call({'op': 'status'})['pid'])"
        ps = [subprocess.Popen([sys.executable, "-c", code, LOOM], env=self.env, stdout=subprocess.PIPE, text=True) for _ in range(20)]
        self.all += ps
        self.assertEqual(len({p.communicate(timeout=120)[0].strip() for p in ps}), 1)
        self.assertEqual(self.server_log().count("started, build"), 1)

    def test_a_newer_loom_replaces_the_server(self):
        self.job("aaaaaaaa-1", "runs", "told")
        self.started("runs")
        self.command_pid()
        self.job("bbbbbbbb-1", "next", 0.1)
        self.waiting(1)
        old = qc.address()["pid"]
        with mock.patch.object(qc, "BUILD", qc.BUILD + 1), mock.patch.object(qc, "_start"):       # its server is not built yet
            self.assertRaises(OSError, qc.connect, True, 2)
        self.until(lambda: (qc.address() or {}).get("pid") not in (old, None), why="another server")
        self.waiting(1)
        self.assertIn("replaced by build", self.server_log())
        self.go()
        self.started("next")

    def test_it_ends_when_nobody_needs_it(self):
        with mock.patch.dict(os.environ, {"LOOM_QUEUE_IDLE": "1.5"}):
            resources.release("aaaaaaaa-1", token=resources.acquire("aaaaaaaa-1", "gpu")["token"])
        pid = qc.address()["pid"]
        self.until(lambda: not procs.born([pid]), 15, "it ended")
        self.assertIsNone(qc.address())
        self.assertEqual(resources.status("gpu")[0]["holders"], [])
        self.assertIsNone(qc.address(), "asking for the status starts none")

    # ---- strangers and noise at its port
    def test_a_stranger_gets_nothing(self):
        resources.acquire("aaaaaaaa-1", "gpu")
        a = qc.address()
        self.assertRaises(OSError, qc.Conn, dict(a, token="guess"))
        for junk in (b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", b"\xff\x00\n", b"[1,2]\n", b'{"op":"status"}\n', b"x" * 200_000):
            with socket.create_connection(("127.0.0.1", a["port"]), timeout=10) as s:
                try:
                    s.sendall(junk)
                    s.shutdown(socket.SHUT_WR)
                    while True:
                        got = s.recv(65536)
                        self.assertNotIn(b"holders", got)
                        if not got:
                            break
                except ConnectionError:
                    pass
        c = qc.connect()
        for bad in ({"op": "nope"}, {"op": "ask"}, {"op": "__init__"}, {"op": 5}, {"op": "ask", "session": "aaaaaaaa", "resource": "x", "units": "y"},
                    {"op": "clear_"}, {}):
            self.assertIn("error", c.ask(bad, 10), bad)
        self.assertEqual(len(c.ask({"op": "status", "resource": "gpu"})["rows"][0]["holders"]), 1, "and it goes on")
        c.close()
        if os.name != "nt":
            for n in os.listdir(self.d):
                if n.startswith("queue-s"):
                    self.assertEqual(os.stat(os.path.join(self.d, n)).st_mode & 0o077 if n.endswith(".json") else 0, 0, n)

    def test_callers_that_hang_up_do_not_cost_the_port(self):
        """2026-12-23: that closed the memory gate's port for good (WinError 64)."""
        resources.acquire("aaaaaaaa-1", "gpu")
        a = qc.address()

        def hang_up():
            for _ in range(40):
                with socket.socket() as s:
                    s.settimeout(3)
                    try:
                        s.connect(("127.0.0.1", a["port"]))
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
                    except OSError:
                        pass
        crowd = [threading.Thread(target=hang_up) for _ in range(8)]
        for t in crowd:
            t.start()
        for t in crowd:
            t.join()
        self.assertEqual(qc.call({"op": "status"})["pid"], a["pid"], "the same server, still there")

    # ---- the file
    def test_waiting_writes_nothing(self):
        self.job("aaaaaaaa-1", "one", 60)
        self.started("one")
        self.command_pid()
        for i in range(1, 5):
            self.job(f"{'bcde'[i - 1] * 8}-1", str(i))
            self.waiting(i)

        def files():
            return {n: os.stat(os.path.join(self.d, n)).st_mtime_ns for n in os.listdir(self.d)}
        time.sleep(1.5 * SLOW)                                  # the line is written shortly after it changed
        at = files()
        time.sleep(4)
        self.assertEqual(files(), at)

    def test_a_broken_file_costs_no_running_job_its_hold(self):
        """A full disk or a power cut left it unreadable: the server asks the jobs, before it gives anything away."""
        self.job("aaaaaaaa-1", "runs", "told")
        self.started("runs")
        self.command_pid()
        for text in ("", "\0" * 200, '{"holds": [', "[]", '{"holds": 5, "fence": "x"}'):
            self.kill_server()
            with open(self.state, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.assertFalse(resources.acquire("bbbbbbbb-1", "gpu", queue=False)["granted"], repr(text))
            self.until(lambda: len(resources.status("gpu")[0]["holders"]) == 1, why="the job reports")
        self.go()
        self.job("cccccccc-1", "next", 0.1)
        self.started("next")

    def test_a_grant_that_could_not_be_written_is_no_grant(self):
        resources.release("x", token=resources.acquire("aaaaaaaa-1", "gpu")["token"])
        os.rename(self.state, self.state + ".away")
        os.mkdir(self.state)                                    # nothing can take the file's place now
        with self.assertRaises(OSError):
            resources.acquire("aaaaaaaa-1", "gpu")
        self.assertEqual(resources.status("gpu")[0]["holders"], [])
        self.job("bbbbbbbb-1", "later", 0.1)
        time.sleep(1.5)
        self.assertEqual(self.at("later", "start"), 0.0)
        os.rmdir(self.state)
        self.started("later")

    def test_a_pid_given_to_another_process_does_not_keep_a_hold(self):
        job = resources.new_job()
        self.assertTrue(resources.acquire("aaaaaaaa-1", "gpu", job=dict(job, proc=[os.getpid(), "1"]))["granted"])
        self.until(lambda: not resources.status("gpu")[0]["holders"], 5, "that process is gone")

    def test_a_living_job_never_loses_its_hold_to_the_clock(self):
        """A computer that slept for a day wakes up with the job still on the GPU, and perhaps another server."""
        self.job("aaaaaaaa-1", "sleeper", "told")
        self.started("sleeper")
        self.command_pid()
        self.kill_server()
        with open(self.state, encoding="utf-8") as fh:
            d = json.load(fh)
        d["holds"][0]["since"] -= 86400
        with open(self.state, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        self.assertFalse(resources.acquire("bbbbbbbb-1", "gpu", queue=False)["granted"])

    # ---- the files of older versions, still used by jobs that were there first
    def write_old(self, holds, queue, name="resources.json"):
        with open(os.path.join(self.d, name), "w", encoding="utf-8") as fh:
            json.dump({"holds": holds, "queue": queue}, fh)

    def test_the_line_of_an_older_loom_goes_first(self):
        now = time.time()
        old = {"resource": "gpu", "session": "aaaaaaaa-123", "units": 1, "purpose": "old", "since": now}
        hold, place = 4 * SLOW, 6 * SLOW                       # seconds until the one ends and the other lapses
        self.write_old([dict(old, expires=now + hold)], [dict(old, session="bbbbbbbb-123", seen=now + place - 900, job="j", proc=None)])
        self.job("dddddddd-1", "new", "told")
        self.until(lambda: len(resources.status("gpu")[0]["queue"]) == 2, why="old and new in one line")
        self.assertEqual([h["purpose"] for h in resources.status("gpu")[0]["holders"]], ["old"])
        self.started("new")
        self.assertGreater(self.at("new", "start"), now + place - 0.5, "after the old hold and the old place")
        held = [h for h in filestate.load(self.old, {})["holds"] if h.get("by")]
        self.assertEqual(len(held), 1, "the old code sees that it is taken")
        self.go()
        self.until(lambda: not [h for h in filestate.load(self.old, {})["holds"] if h.get("by")], why="and that it is free again")

    def test_a_script_that_took_it_with_the_old_code_can_start_a_job(self):
        """With others waiting behind it in the old line."""
        now = time.time()
        old = {"resource": "gpu", "units": 1, "since": now}
        self.write_old([dict(old, session="aaaaaaaa-1", expires=now + 900)], [dict(old, session="bbbbbbbb-1", seen=now)])
        self.assertEqual(self.job("aaaaaaaa-1", "mine", 0.1).wait(20 * SLOW), 0)
        self.assertEqual(resources.release("aaaaaaaa-1")["released"], ["gpu"], "and it can still give it back")
        self.assertEqual(filestate.load(self.old, {})["holds"], [])

    def test_a_session_that_asked_with_the_old_code_takes_its_place_along(self):
        """2026-12-24: the new request waited behind the old one, which nobody renewed, and 13 jobs behind both."""
        now = time.time()
        old = {"resource": "gpu", "units": 1}
        for name in ("resource-queue.json", "resources.json"):
            with self.subTest(name):
                self.write_old([], [dict(old, session="aaaaaaaa-1", since=now - 100, seen=now), dict(old, session="cccccccc-1", since=now - 50, seen=now)], name)
                self.assertTrue(resources.acquire("aaaaaaaa-1", "gpu")["granted"], "it was first, and still is")
                left = filestate.load(os.path.join(self.d, name), {})
                self.assertEqual([q["session"] for q in left["queue"]], ["cccccccc-1"])
                self.assertFalse(resources.acquire("dddddddd-1", "gpu")["granted"])
                resources.release("aaaaaaaa-1")
                self.assertFalse(resources.acquire("dddddddd-1", "gpu")["granted"], "the old line goes on: c was before d")
                self.assertTrue(resources.acquire("cccccccc-1", "gpu")["granted"])
                resources.release("cccccccc-1")
                resources.release("dddddddd-1")

    def test_a_session_that_holds_it_with_the_old_code_renews_it_with_the_new(self):
        now = time.time()
        old = {"resource": "gpu", "units": 1, "since": now}
        self.write_old([dict(old, session="aaaaaaaa-1", expires=now + 900)], [dict(old, session="bbbbbbbb-1", seen=now)])
        r = resources.acquire("aaaaaaaa-1", "gpu")
        self.assertTrue(r["granted"] and r["renewed"], r)
        self.assertEqual(len(resources.status("gpu")[0]["holders"]), 1)
        resources.release("aaaaaaaa-1")
        self.until(lambda: filestate.load(self.old, {})["holds"] == [], why="nothing is left")

    def test_who_does_not_come_for_its_turn_holds_nobody_up(self):
        with mock.patch.dict(os.environ, {"LOOM_QUEUE_ANSWER_WITHIN": str(3 * SLOW)}):
            a = resources.acquire("aaaaaaaa-1", "gpu", ttl_s=600)
        self.assertEqual(resources.acquire("bbbbbbbb-1", "gpu")["position"], 1)
        self.job("cccccccc-1", "job", 0.1)
        self.waiting(2)
        resources.release("aaaaaaaa-1", token=a["token"])
        self.started("job")
        self.assertEqual([q["session"] for q in resources.status("gpu")[0]["queue"]], ["bbbbbbbb-1"], "b keeps its place")
        self.until(lambda: resources.acquire("bbbbbbbb-1", "gpu")["granted"], why="and gets it when it asks")

    def test_a_jammed_old_file_does_not_hold_up_the_status(self):
        """Hooks ask for it before a session's every step. 2026-12-24: 12 s once, behind the lock of the old file."""
        now = time.time()
        self.write_old([{"resource": "gpu", "session": "aaaaaaaa-1", "units": 1, "since": now, "expires": now + 900}], [])
        self.job("bbbbbbbb-1", "new", 60)
        self.waiting(1)
        hold = ("import sys, time; sys.path.insert(0, sys.argv[1]); from loom import filestate\n"
                "with filestate.locked(sys.argv[2]):\n    print('locked', flush=True); time.sleep(12)")
        p = subprocess.Popen([sys.executable, "-c", hold, LOOM, self.old], stdout=subprocess.PIPE, text=True)
        self.all.append(p)
        self.assertEqual(p.stdout.readline().strip(), "locked")
        took = []
        for _ in range(12):
            t = time.time()
            r = resources.status("gpu")[0]
            took.append(time.time() - t)
            self.assertEqual((len(r["holders"]), len(r["queue"])), (1, 1))
            time.sleep(0.4)
        self.assertLess(max(took), 1.0 * SLOW, took)
        self.kill_server()                                      # and without one
        t = time.time()
        resources.status("gpu")
        self.assertLess(time.time() - t, 2.5 * SLOW)

    def test_what_a_dead_server_left_in_the_old_file_goes(self):
        self.write_old([], [])
        self.job("aaaaaaaa-1", "one", 60)
        self.started("one")
        child = self.command_pid()
        self.assertEqual(len(filestate.load(self.old, {})["holds"]), 1)
        self.kill_server()
        self.kill(self.all[0])
        self.kill_pid(child)
        self.job("bbbbbbbb-1", "two", 0.1)
        self.started("two")
        self.until(lambda: filestate.load(self.old, {})["holds"] == [], why="nothing is left")


class Procs(unittest.TestCase):
    def test_a_process_runs_until_it_ends(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        who = [p.pid, procs.born([p.pid])[p.pid]]
        self.assertTrue(procs.running(who, procs.born([p.pid])))
        self.assertIsNone(p.poll(), "asking does not end it (os.kill(pid, 0) does, on Windows)")
        p.kill()
        time.sleep(0.3)
        self.assertFalse(procs.running(who, procs.born([p.pid])), "also before its parent has collected it")
        p.wait()

    def test_what_cannot_be_told_counts_as_running(self):
        self.assertTrue(procs.running([5, "1"], {5: procs.UNKNOWN}))


if __name__ == "__main__":
    unittest.main()
