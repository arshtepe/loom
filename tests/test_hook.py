"""hook.py: one answer from loom's checks and the memory hooks memex declares (a fake manifest here)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import support
import hook
from loom import env, filestate, locks

FAKE = tempfile.mkdtemp(prefix="loom-fake-memex-")


def script(name: str, code: int = 0, out: str = "", err: str = "") -> str:
    with open(os.path.join(FAKE, name), "w") as fh:
        fh.write("import sys, json\njson.load(sys.stdin)\n"
                 f"sys.stdout.write({out!r})\nsys.stderr.write({err!r})\nsys.exit({code})\n")
    return name


def manifest(m: dict) -> None:
    with open(os.path.join(FAKE, "manifest.json"), "w") as fh:
        json.dump(m, fh)


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.hooks, self.manifest = env.MEMEX_HOOKS, hook.MEMEX_MANIFEST
        env.MEMEX_HOOKS, hook.MEMEX_MANIFEST = FAKE, os.path.join(FAKE, "manifest.json")
        filestate.save(locks.STORE, {})

    def tearDown(self):
        env.MEMEX_HOOKS, hook.MEMEX_MANIFEST = self.hooks, self.manifest

    def test_session_start_is_memory_then_the_board(self):
        manifest({"SessionStart": [{"script": script("start.py", out="# Memories from past sessions\n- a rule")}]})
        code, out, _ = hook.dispatch("SessionStart", {"session_id": "TSTH-S001-x", "cwd": support.TMP})
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("# Memories from past sessions"))
        self.assertIn("Pass your session id as `session` to path_lock", out)

    def test_a_memory_block_stops_the_call_with_its_message(self):
        manifest({"PreToolUse": [{"matcher": "Bash", "script": script("guard.py", 2, err="Memory: read 1a2b first")},
                                 {"matcher": "Bash", "script": script("ctx.py", out="ignored")}]})
        code, _, err = hook.dispatch("PreToolUse", {"session_id": "TSTH-P001", "tool_name": "Bash",
                                                    "tool_input": {"command": "ls"}, "cwd": support.TMP})
        self.assertEqual((code, err), (2, "Memory: read 1a2b first"))

    def test_matchers_pick_the_memory_hooks(self):
        manifest({"PreToolUse": [{"matcher": "Agent|Task", "script": script("agent.py", 2, err="no")}]})
        code, _, _ = hook.dispatch("PreToolUse", {"session_id": "TSTH-P002", "tool_name": "Bash",
                                                  "tool_input": {"command": "ls"}, "cwd": support.TMP})
        self.assertEqual(code, 0, "an Agent-only hook does not run for Bash")

    def test_stop_blocks_and_contexts_are_merged(self):
        manifest({"Stop": [{"script": script("a.py", out=json.dumps({"decision": "block", "reason": "say what ran"}))},
                           {"script": script("b.py", out=json.dumps({"decision": "block", "reason": "feedback for 1a2b"}))},
                           {"script": script("c.py")}]})
        code, out, _ = hook.dispatch("Stop", {"session_id": "TSTH-T001"})
        d = json.loads(out)
        self.assertEqual((code, d["decision"]), (0, "block"))
        self.assertIn("say what ran", d["reason"])
        self.assertIn("feedback for 1a2b", d["reason"])

    def test_a_hanging_memory_hook_does_not_hang_the_session(self):
        with open(os.path.join(FAKE, "slow.py"), "w") as fh:
            fh.write("import time\ntime.sleep(30)\n")
        manifest({"UserPromptSubmit": [{"script": "slow.py", "timeout": 1}]})
        code, _, _ = hook.dispatch("UserPromptSubmit", {"session_id": "TSTH-U001", "prompt": "hi", "cwd": support.TMP})
        self.assertEqual(code, 0)

    def test_a_second_session_on_the_same_file_is_stopped_before_memory_runs(self):
        manifest({"PreToolUse": [{"matcher": "Write", "script": script("mem.py", 2, err="memory ran")}]})
        repo = tempfile.mkdtemp(prefix="loom-guard-", dir=os.path.expanduser("~"))   # not /tmp: the guard skips it
        try:
            subprocess.run(["git", "init", "-q", repo], check=True)
            f = os.path.join(repo, "shared.txt")
            manifest({"PreToolUse": []})
            a = hook.dispatch("PreToolUse", {"session_id": "TSTH-A001", "tool_name": "Write", "tool_input": {"file_path": f}, "cwd": repo})
            self.assertEqual(a[0], 0)
            manifest({"PreToolUse": [{"matcher": "Write", "script": "mem.py"}]})
            code, _, err = hook.dispatch("PreToolUse", {"session_id": "TSTH-B002", "tool_name": "Write", "tool_input": {"file_path": f},
                                                        "cwd": repo})
            self.assertEqual(code, 2)
            self.assertIn("BLOCKED", err)
            self.assertNotIn("memory ran", err)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_phase_lookups_wait_while_a_batch_job_holds_the_lan_box(self):
        from loom import resources
        entries = [{"script": "path_guard.py"}, {"script": "phase_recall.py", "args": ["pre"]}]
        filestate.save(resources.STORE, {})
        self.assertEqual(hook.skip_phase_recall(entries), entries)
        resources.acquire("TSTH-L001", "lan-llm", purpose="eval")
        self.assertEqual(hook.skip_phase_recall(entries), [{"script": "path_guard.py"}])
        resources.release("TSTH-L001")

    def test_the_cli_never_exits_with_anything_but_0_or_2(self):
        manifest({"SessionStart": [{"script": script("boom.py", 3, err="crash")}]})
        p = subprocess.run([sys.executable, os.path.join(support.LOOM, "hook.py"), "SessionStart"], input="not json",
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
