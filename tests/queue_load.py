"""The job queue under load: many jobs on a few resources, some of them killed on the way, and the server too.

    python3 tests/queue_load.py [--jobs 200] [--kill 20] [--kill-server 5] [--resources 4] [--work 0.6] [--seconds 300]
                                [--old1 <loom from before 2026-12-23> --n1 20] [--old2 <loom of 2026-12-24> --n2 20]

Every command checks from the inside that nobody else works on its resource. --old1 and --old2 run jobs with older
versions, which use files, next to the others. Prints what went wrong; the exit code says whether anything did."""
import argparse
import json
import os
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [HERE, os.path.join(HERE, "tests")]
import queue_cases  # noqa: E402
from loom import procs, queue_client as qc  # noqa: E402

ap = argparse.ArgumentParser()
for name, value in (("jobs", 200), ("kill", 20), ("kill-server", 5), ("resources", 4), ("n1", 0), ("n2", 0)):
    ap.add_argument(f"--{name}", type=int, default=value)
ap.add_argument("--old1", default="")
ap.add_argument("--old2", default="")
ap.add_argument("--work", type=float, default=0.6)
ap.add_argument("--seconds", type=float, default=300)
a = ap.parse_args()
rnd, d = random.Random(7), tempfile.mkdtemp(prefix="loomload-")
qc.FOLDER = d
env = dict(os.environ, LOOM_QUEUE_DIR=d, LOOM_QUEUE_IDLE="20", LESSONS_RESOURCES_CONFIG=os.path.join(d, "none.json"))
one, two_ = os.path.join(d, "resources.json"), os.path.join(d, "resource-queue.json")
kinds = {"new": (HERE, env), "old1": (a.old1, dict(env, LESSONS_RESOURCES_FILE=one)),
         "old2": (a.old2, dict(env, LESSONS_RESOURCES_FILE=two_, LESSONS_RESOURCES_OLD_FILE=one))}
names = [f"r{i}" for i in range(a.resources)]
for r in names:
    os.mkdir(os.path.join(d, r))
inside = os.path.join(d, "inside.py")
with open(inside, "w", encoding="utf-8") as fh:
    fh.write(queue_cases.INSIDE)
rest = ["old2"] * a.n2 + ["new"] * (a.jobs - a.n1 - a.n2)
rnd.shuffle(rest)
t0, jobs = time.time(), []
for i, kind in enumerate(["old1"] * a.n1 + rest):
    if a.n1 and i == a.n1:
        time.sleep(6)                                      # nobody starts the oldest version any more once there is a newer one
    root, e = kinds[kind]
    r, log = names[i % len(names)], open(os.path.join(d, f"{i}.txt"), "w", encoding="utf-8")
    p = subprocess.Popen([sys.executable, os.path.join(root, "tools", "resource.py"), "run", r, "--session", f"{i:08x}-load",
                          "--purpose", "a render of five minutes", "--wait", "3600", "--",
                          sys.executable, inside, os.path.join(d, r), f"j{i}", str(round(a.work * rnd.uniform(.5, 1.5), 2))],
                         env=e, stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    jobs.append({"p": p, "log": log, "kind": kind, "killed": False})
    time.sleep(0.03)
started, at, to_kill, servers, most = time.time() - t0, time.time(), a.kill, a.kill_server, 0
server_at = time.time()
while time.time() - t0 < a.seconds and any(j["p"].poll() is None for j in jobs):
    alive = [j for j in jobs if j["p"].poll() is None and j["kind"] == "new"]
    most = max(most, len(alive))
    if to_kill and alive and time.time() - at > 0.5:
        j = rnd.choice(alive)
        j["p"].kill()
        j["killed"], to_kill, at = True, to_kill - 1, time.time()
    if servers and time.time() - server_at > 4:
        s = qc.address()
        if s and procs.running([s["pid"], s["born"]], procs.born([s["pid"]])):
            os.kill(s["pid"], 15 if os.name == "nt" else 9)
            servers, server_at = servers - 1, time.time()
    time.sleep(0.05)
took = time.time() - t0
stuck = [j for j in jobs if j["p"].poll() is None]
for j in stuck:
    j["p"].kill()
for j in jobs:
    j["p"].wait()
    j["log"].close()
text = [open(j["log"].name, encoding="utf-8", errors="replace").read() for j in jobs]
two, gaps, done = 0, [], 0
for r in names:
    try:
        lines = [x.split() for x in open(os.path.join(d, r, "log"), encoding="utf-8")]
    except OSError:
        continue
    two += sum(x[2] == "TWO-AT-ONCE" for x in lines)
    end = None
    for t, _, what in lines:
        if what == "end":
            end, done = float(t), done + 1
        elif what == "start" and end:
            gaps.append(float(t) - end)
failed = [i for i, j in enumerate(jobs) if not j["killed"] and j not in stuck and j["p"].returncode]
with open(os.path.join(d, "queue-server.log"), encoding="utf-8") as fh:
    log = fh.read()
odd = [x for x in log.splitlines() if re.search(r"keeper:|died:|accept:|no thread|could not", x)]
try:
    with open(os.path.join(d, "queue-state.json"), encoding="utf-8") as fh:
        left = json.load(fh)
except (OSError, ValueError):
    left = {"holds": ["?"], "line": ["?"]}
print(f"{a.jobs} jobs ({a.n1} oldest version, {a.n2} middle version), {sum(j['killed'] for j in jobs)} killed on the way, the server "
      f"{a.kill_server - servers} times; {a.resources} resources; all started within {started:.0f} s, finished in {took:.0f} s")
print(f"  two at once: {two}   crashed: {len(failed)}   not finished: {len(stuck)}   commands completed: {done}")
if gaps:
    gaps.sort()
    print(f"  from one job's end to the next one's start: median {statistics.median(gaps):.2f} s, 95% {gaps[int(len(gaps) * .95) - 1]:.1f} s, "
          f"longest {gaps[-1]:.1f} s")
print(f"  servers started: {log.count('started, build')}   left behind: {len(left['holds'])} holds, {len(left['line'])} places   "
      f"complaints in its log: {len(odd)}")
for x in odd[:5]:
    print("   ", x[:200])
for i in failed[:3]:
    print("  ---", jobs[i]["p"].returncode, jobs[i]["kind"], re.sub(r"\s+", " ", text[i][-500:]))
for j in stuck[:3]:
    print("  --- stuck", j["kind"], re.sub(r"\s+", " ", text[jobs.index(j)][-300:]))
sys.exit(bool(two or failed or stuck))
