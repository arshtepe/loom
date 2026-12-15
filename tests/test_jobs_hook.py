"""Background jobs at the tool call (loom/guards.py): a background Bash call goes on the board, a session starting
one hears what else runs, once per change, and a completion notice ends it."""
import unittest

import support
SCRATCH = support.TMP   # scratch state
from loom import filestate, guards, jobs

BG = {"command": "node render.js intro --full", "description": "Render the intro video", "run_in_background": True}


class Started(unittest.TestCase):
    def setUp(self):
        filestate.save(jobs.STORE, {})

    def test_foreground_commands_are_not_jobs(self):
        self.assertEqual(guards.job_started("TSTJ-A001", "toolu_1", {"command": "ls"}, "/d"), "")
        self.assertEqual(jobs.running(), [])

    def test_others_hear_about_it_once_per_change(self):
        self.assertEqual(guards.job_started("TSTJ-A001", "toolu_a1", BG, "/d/video/studio"), "", "nobody else runs anything")
        note = guards.job_started("TSTJ-B002", "toolu_b1", {**BG, "description": "Sim"}, "/d")
        self.assertIn("Render the intro video", note)
        self.assertNotIn("Sim", note, "not told about its own job")
        self.assertEqual(guards.job_started("TSTJ-B002", "toolu_b2", {**BG, "description": "Sim 2"}, "/d"), "",
                         "same jobs as last time: nothing printed")

    def test_secrets_in_a_command_do_not_reach_the_board(self):
        guards.job_started("TSTJ-C003", "toolu_c1", {"command": "API_KEY=abc123 run.sh", "run_in_background": True}, "/d")
        self.assertNotIn("abc123", jobs.running()[0]["what"])


class Ended(unittest.TestCase):
    NOTICE = "<task-notification>\n<tool-use-id>toolu_e1</tool-use-id>\n<status>{}</status>\n</task-notification>"

    def test_a_final_status_ends_the_job(self):
        for status in ("completed", "failed", "killed"):
            guards.job_started("TSTJ-E001", "toolu_e1", BG, "/d")
            self.assertTrue(guards.job_ended(self.NOTICE.format(status)), status)
            self.assertNotIn("toolu_e1", [j["id"] for j in jobs.running()])

    def test_other_notices_do_not(self):
        self.assertFalse(guards.job_ended("<task-notification><summary>Monitor event: x</summary>"))
        self.assertFalse(guards.job_ended(self.NOTICE.format("running")))


if __name__ == "__main__":
    unittest.main()
