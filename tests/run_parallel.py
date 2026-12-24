"""Run the tests of one module side by side, each in a process of its own: python3 run_parallel.py queue_cases [-j 8]"""
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

jobs = int(sys.argv[sys.argv.index("-j") + 1]) if "-j" in sys.argv else 8


def names(suite):
    for t in suite:
        yield from names(t) if isinstance(t, unittest.TestSuite) else [t.id()]


def run(name):
    t = time.time()
    p = subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", name], capture_output=True, encoding="utf-8", errors="replace")
    return name, p.returncode, time.time() - t, p.stderr


if __name__ == "__main__":
    todo, t0 = list(names(unittest.defaultTestLoader.loadTestsFromName(sys.argv[1]))), time.time()
    with ThreadPoolExecutor(jobs) as pool:
        done = list(pool.map(run, todo))
    for name, code, secs, err in done:
        what = "FAILED" if code else "skipped" if "skipped=" in err else "ok"
        print(f"{what:8}{secs:6.1f} s  {name.split('.')[-1]}" + (f"\n{err}" if code else ""))
    bad = sum(bool(c) for _, c, _, _ in done)
    print(f"{len(done)} tests, {bad} failed, {time.time() - t0:.0f} s")
    sys.exit(bool(bad))
