"""The checks at a tool call (loom/guards.py). Run under /usr/bin/python3 (3.9) as well: that is what hooks run on."""
from __future__ import annotations

import tempfile
import unittest

import support
SCRATCH = support.TMP   # scratch state
from loom import filestate, guards, resources

guard = res_guard = guards


class RepoOf(unittest.TestCase):
    def test_repo_of_survives_a_folder_without_git(self):
        # 2026-09-10: a misplaced edit made repo_of crash on repos with no remote; the guard is live everywhere
        root, remote, branch = guard.repo_of(tempfile.mkdtemp())
        self.assertIsInstance((root, remote, branch), tuple)


class ResourceWait(unittest.TestCase):
    """Commands that need a shared resource wait while another session holds it (2026-09-15: two sessions ran the test
    suite at once and broke each other's runs)."""

    CFG = {"resources": {"lan-llm": {"commands": [r"eval/run_eval\.py"]},
                         "test-server": {"commands": [r"unittest[^|;&]*tests[./](integration|unit)", "(unclosed"]}}}

    def test_matching_commands_need_the_resource(self):
        self.assertEqual(res_guard.resources_needed("python3 eval/run_eval.py --model m", self.CFG), ["lan-llm"])
        self.assertEqual(res_guard.resources_needed("python3 -m unittest tests.unit.test_selector", self.CFG),
                         ["test-server"])
        self.assertEqual(res_guard.resources_needed("ls tests/unit", self.CFG), [], "a bad pattern is skipped")

    def test_a_command_already_queueing_for_it_passes(self):
        cmd = "python3 tools/resource.py run lan-llm --session s --purpose eval -- python3 eval/run_eval.py"
        self.assertEqual(res_guard.resources_needed(cmd, self.CFG), [])

    def test_only_other_sessions_count_as_holders(self):
        row = {"holders": [{"session": "cc1cc43b-3f9"}, {"session": "95c2c85f"}]}
        self.assertEqual(res_guard.held_by_others(row, "cc1cc43b-3f9b-4bb9-b28f"), [{"session": "95c2c85f"}])
        self.assertEqual(res_guard.held_by_others({"holders": []}, "x"), [])

    def test_a_held_resource_stops_another_session_and_says_how_to_queue(self):
        filestate.save(resources.STORE, {})
        self.assertEqual(res_guard.resource_wait("TSTG-B002", "python3 eval/run_eval.py"), "", "free: nothing to say")
        resources.acquire("TSTG-A001", "lan-llm", purpose="eval sweep")
        msg = res_guard.resource_wait("TSTG-B002", "python3 eval/run_eval.py")
        self.assertIn("WAIT: `lan-llm` is held by session TSTG-A00", msg)
        self.assertIn("resource.py run lan-llm", msg)
        self.assertEqual(res_guard.resource_wait("TSTG-A001", "python3 eval/run_eval.py"), "", "the holder runs it")
        resources.release("TSTG-A001")



class PatchFiles(unittest.TestCase):
    def test_every_file_of_a_patch_is_checked(self):
        import os
        import shutil
        import subprocess
        from loom import locks
        filestate.save(locks.STORE, {})
        repo = tempfile.mkdtemp(prefix="loom-patch-", dir=os.path.expanduser("~"))
        try:
            subprocess.run(["git", "init", "-q", repo], check=True)
            a, b = os.path.join(repo, "a.py"), os.path.join(repo, "b.py")
            self.assertEqual(guards.lock_check("TSTG-PA01", "Edit", {"file_path": b}, repo), "")
            msg = guards.lock_check("TSTG-PB02", "Edit", {"file_path": a, "patch_files": [a, b]}, repo)
            self.assertIn("BLOCKED", msg, "the second file of the patch is another session's")
        finally:
            shutil.rmtree(repo, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
