"""Shared setup for loom's tests: loom and the memex checkout it runs against (MEMEX_CORE,
default ~/.memex/memex) go on sys.path, and every state file and log goes to a scratch folder."""
from __future__ import annotations

import json
import os
import sys
import tempfile

LOOM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="loom-test-")
os.environ["LOOM_STATE_DIR"] = os.path.join(TMP, "state")
os.environ.update(LOOM_QUEUE_IDLE="5", LOOM_QUEUE_TESTS="1")            # the queue server ends soon after the tests
os.environ.setdefault("LESSONS_SERVER", "http://127.0.0.1:9")          # nothing listens: memory hooks fail open
os.environ.setdefault("LESSONS_HOOK_LOG_DIR", os.path.join(TMP, "logs"))
os.environ.setdefault("LESSONS_HOOK_STATE_DIR", os.path.join(TMP, "hook-state"))
os.environ.setdefault("CLAUDE_CONFIG_DIR", os.path.join(TMP, "claude"))
# a resource config of its own: gpu exclusive, sims three at a time, lan-llm for eval runs
os.environ["LESSONS_RESOURCES_CONFIG"] = os.path.join(TMP, "resources-config.json")
with open(os.environ["LESSONS_RESOURCES_CONFIG"], "w") as _fh:
    json.dump({"default_capacity": 1, "resources": {"gpu": {"capacity": 1}, "sims": {"capacity": 3},
                                                    "lan-llm": {"capacity": 1, "commands": [r"eval/run_eval\.py"]}}}, _fh)
if LOOM not in sys.path:
    sys.path.insert(0, LOOM)
from loom import env  # noqa: E402

env.use_memex()


def clear_queue() -> None:
    """No holds and nobody waiting, for a test that starts from there."""
    from loom import queue_client
    queue_client.call({"op": "clear"})
