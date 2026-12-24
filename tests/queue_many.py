"""How many can wait: N connections in line on one server, from this one process. python3 tests/queue_many.py [N]"""
import os
import statistics
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
d = tempfile.mkdtemp(prefix="loommany-")
os.environ.update(LOOM_QUEUE_DIR=d, LOOM_QUEUE_IDLE="5", LESSONS_RESOURCES_CONFIG=os.path.join(d, "none.json"))
from loom import procs, queue_client as qc, resources  # noqa: E402

n = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
if os.name != "nt":
    import resource
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(10240, resource.getrlimit(resource.RLIMIT_NOFILE)[1]),) * 2)
me = procs.myself()


def until(c, event, seconds):
    end = time.monotonic() + seconds
    while True:
        m = c.recv(max(0.01, end - time.monotonic()))
        if m.get("event") == event:
            return m


t = time.time()
line = []
for i in range(n):
    c = qc.connect()
    c.send({"op": "join", "session": f"{i:08x}-many", "resource": "gpu", "purpose": "p", "key": f"k{i}", "proc": me, "since": time.time()})
    line.append(c)
until(line[0], "granted", 60)
last = until(line[-1], "waiting", 60)
print(f"{n} connections: all in line after {time.time() - t:.1f} s, the last one is #{last['position']}")
asked = []
for _ in range(50):
    t = time.time()
    rows = resources.status("gpu")
    asked.append((time.time() - t) * 1000)
print(f"  status with {len(rows[0]['queue'])} waiting: median {statistics.median(asked):.0f} ms, slowest {max(asked):.0f} ms")
turns, seen = [], []
for i in range(min(n - 1, 300)):
    t = time.time()
    line[i].send({"op": "release", "key": f"k{i}"})
    m = until(line[i + 1], "granted", 60)
    turns.append((time.time() - t) * 1000)
    seen.append(m["fence"])
print(f"  {len(turns)} turns one after another, in order: {seen == sorted(set(seen))}; from release to the next one's turn: "
      f"median {statistics.median(turns):.0f} ms, slowest {max(turns):.0f} ms")
if os.name != "nt":
    import subprocess
    print("  the server:", subprocess.run(["ps", "-o", "rss=,time=", "-p", str(qc.address()["pid"])], capture_output=True, text=True).stdout.split(), "KB, processor time")
t = time.time()
for c in line:
    c.close()
while resources.status("gpu")[0]["queue"] and time.time() - t < 60:
    time.sleep(0.1)
print(f"  all hung up; the line was empty after {time.time() - t:.1f} s (this process still lives: places are kept "
      f"{45} s for it)" if time.time() - t > 30 else f"  all hung up; the line was empty after {time.time() - t:.1f} s")
