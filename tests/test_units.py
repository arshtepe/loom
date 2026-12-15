"""The stores: the lock table, shared resources, the background-jobs board, the session board."""
from __future__ import annotations

import os
import time
import unittest
from unittest import mock

import support
SCRATCH = support.TMP   # scratch state, resource config

from loom import filestate, jobs, locks, presence, resources  # noqa: E402


def target(path, op, root, remote="acme/coop", branch="feature"):
    return {"path": path, "op": op, "root": root, "remote": remote, "branch": branch, "why": op}


class Locks(unittest.TestCase):
    def setUp(self):
        filestate.save(locks.STORE, {})

    def check(self, s, *t):
        return locks.check(s, list(t))

    def test_two_sessions_share_a_checkout_on_different_files(self):
        self.assertTrue(self.check("TSTUNIT-A001", target("/c/web/a.ts", "edit", "/c"))["allowed"])
        self.assertTrue(self.check("TSTUNIT-B001", target("/c/api/b.ts", "edit", "/c"))["allowed"])

    def test_same_file_is_stopped(self):
        self.check("TSTUNIT-A001", target("/c/web/a.ts", "edit", "/c"))
        r = self.check("TSTUNIT-B001", target("/c/web/a.ts", "edit", "/c"))
        self.assertFalse(r["allowed"])
        self.assertEqual(r["denials"][0]["type"], "same_file")

    def test_branch_switch_waits_for_others(self):
        self.check("TSTUNIT-A001", target("/c/web/a.ts", "edit", "/c"))
        r = self.check("TSTUNIT-B001", target("/c", "branch", "/c"))
        self.assertEqual([d["type"] for d in r["denials"]], ["busy_checkout"])

    def test_session_id_prefixes_are_one_session(self):
        # 2026-09-10: a session was blocked by its own lease, recorded under 8 chars and checked under 12
        self.check("TSTUNIT-A001", target("/c/web/a.ts", "edit", "/c"))
        self.assertTrue(presence.same_session("TSTUNIT-A001", "TSTUNIT-"))
        self.assertFalse(presence.same_session("TSTUNIT-A001", "TSTUNIT"), "7 chars is too short to be sure")
        self.assertTrue(self.check("TSTUNIT-", target("/c/web/a.ts", "edit", "/c"))["allowed"])

    def test_claim_require_free_refuses_a_busy_checkout(self):
        self.check("TSTUNIT-A001", target("/c/web/a.ts", "edit", "/c"))
        self.assertFalse(locks.claim("TSTUNIT-B001", "/c", "new task", require_free=True)["granted"])
        self.assertTrue(locks.claim("TSTUNIT-B001", "/d", "new task", require_free=True)["granted"])


class Jobs(unittest.TestCase):
    """Background jobs on the board (jobs/hooks/jobs.py): shown to other sessions on this machine until they end."""

    def test_a_job_is_seen_by_others_until_it_ends(self):
        jobs.start("TSTUNIT-J001", "toolu_j1", "Render reel (`node render.js`)", "/d/video/studio")
        mine = [j["id"] for j in jobs.running(exclude="TSTUNIT-J001")]
        self.assertNotIn("toolu_j1", mine, "a session is not told about its own job")
        others = jobs.running(exclude="TSTUNIT-J999")
        row = next(j for j in others if j["id"] == "toolu_j1")
        self.assertIn("studio: Render reel", row["line"])
        self.assertTrue(jobs.end("toolu_j1"))
        self.assertNotIn("toolu_j1", [j["id"] for j in jobs.running()])
        self.assertFalse(jobs.end("toolu_j1"), "ending twice is a no-op")

    def test_session_end_takes_its_jobs(self):
        jobs.start("TSTUNIT-J002", "toolu_j2", "x")
        jobs.end_session("TSTUNIT-J002")
        self.assertNotIn("toolu_j2", [j["id"] for j in jobs.running()])

    def test_a_job_whose_end_was_never_seen_expires(self):
        jobs.start("TSTUNIT-J003", "toolu_j3", "x")
        with mock.patch.object(jobs, "JOB_MAX_S", -1):
            self.assertNotIn("toolu_j3", [j["id"] for j in jobs.running()])

    def test_another_machines_jobs_are_not_listed(self):
        jobs.start("TSTUNIT-J004", "toolu_j4", "x", device="some-other-pc")
        self.assertNotIn("toolu_j4", [j["id"] for j in jobs.running()])

    def test_a_job_that_stops_renewing_drops_off(self):
        jobs.start("TSTUNIT-J005", "proc-5", "x (ComfyUI)", ttl_s=60)
        self.assertIn("proc-5", [j["id"] for j in jobs.running()])
        with mock.patch.object(jobs.time, "time", return_value=time.time() + 120):
            self.assertNotIn("proc-5", [j["id"] for j in jobs.running()], "not renewed: the process is gone")
        started = jobs._load()["proc-5"]["started"]
        jobs.start("TSTUNIT-J005", "proc-5", "x (ComfyUI)", ttl_s=60)
        self.assertEqual(jobs._load()["proc-5"]["started"], started, "a renewal keeps the start")

    def test_a_script_already_listed_by_its_session_is_not_listed_twice(self):
        jobs.start("TSTUNIT-J006", "toolu_6", "Render (`node render.js intro --full`)")
        self.assertFalse(jobs.start("TSTUNIT-J006", "proc-6", "render.js intro --full (ComfyUI)",
                                            unless_listed="render.js"))
        self.assertTrue(jobs.start("TSTUNIT-J007", "proc-7", "render.js outro (ComfyUI)",
                                           unless_listed="render.js"), "a run no session listed is shown")


class Resources(unittest.TestCase):
    A, B, C = "TSTUNIT-RA01", "TSTUNIT-RB02", "TSTUNIT-RC03"

    def setUp(self):
        filestate.save(resources.STORE, {})

    def g(self, r):
        return r["granted"], r.get("position")

    def test_exclusive_queue_is_first_come(self):
        self.assertEqual(self.g(resources.acquire(self.A, "gpu", purpose="render")), (True, None))
        r = resources.acquire(self.B, "gpu")
        self.assertEqual(self.g(r), (False, 1))
        self.assertEqual(r["holders"][0]["purpose"], "render")
        self.assertEqual(self.g(resources.acquire(self.C, "gpu")), (False, 2))
        resources.release(self.A, "gpu")
        self.assertEqual(self.g(resources.acquire(self.C, "gpu")), (False, 2), "C must not jump ahead of B")
        self.assertEqual(self.g(resources.acquire(self.B, "gpu")), (True, None))

    def test_renew_does_not_queue(self):
        resources.acquire(self.A, "gpu")
        resources.acquire(self.B, "gpu")
        self.assertTrue(resources.acquire(self.A, "gpu")["renewed"])

    def test_limited_capacity_with_units(self):
        self.assertTrue(resources.acquire(self.A, "sims", units=2)["granted"])
        self.assertTrue(resources.acquire(self.B, "sims", units=1)["granted"])
        self.assertEqual(self.g(resources.acquire(self.C, "sims", units=1)), (False, 1))
        self.assertIn("error", resources.acquire(self.C, "sims", units=4))

    def test_undeclared_names_are_exclusive(self):
        self.assertTrue(resources.acquire(self.A, "ios-device")["granted"])
        self.assertFalse(resources.acquire(self.B, "ios-device")["granted"])

    def test_expiry_and_queue_lapse(self):
        resources.acquire(self.A, "gpu", ttl_s=0.1)
        time.sleep(0.2)
        self.assertTrue(resources.acquire(self.B, "gpu")["granted"])
        old = resources.QUEUE_TTL
        try:
            resources.QUEUE_TTL = 0.1
            resources.acquire(self.C, "gpu")
            time.sleep(0.2)
            self.assertEqual(resources.status("gpu")[0]["queue"], [])
        finally:
            resources.QUEUE_TTL = old

    def test_release_all(self):
        resources.acquire(self.A, "gpu")
        resources.acquire(self.A, "sims")
        resources.acquire(self.B, "gpu")
        self.assertEqual(sorted(resources.release(self.A)["released"]), ["gpu", "sims"])
        # nothing is pushed to a waiter: B is still queued until it asks again
        self.assertEqual(resources.release(self.B)["left_queue"], ["gpu"])

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            resources.acquire("", "gpu")


class Presence(unittest.TestCase):
    def test_update_describe_end(self):
        presence.update("TSTUNIT-P001", ask="fix the build", root="/p/webapp/1/webapp", branch="feat/x", account="me@x.com")
        line = presence.describe(presence.get("TSTUNIT-P001"))
        for part in ("TSTUNIT-", "[me@x.com]", "1/webapp@feat/x", "asked: fix the build"):
            self.assertIn(part, line)
        self.assertTrue(presence.end("TSTUNIT-P001"))
        self.assertIsNone(presence.get("TSTUNIT-P001"))

    def test_explicit_status_wins_over_the_last_ask(self):
        presence.update("TSTUNIT-P002", ask="something old")
        presence.update("TSTUNIT-P002", status="rendering the intro video")
        self.assertIn("rendering the intro video", presence.describe(presence.get("TSTUNIT-P002")))



class PrivateState(unittest.TestCase):
    def test_what_other_sessions_see_has_no_secrets_and_the_files_are_private(self):
        e = presence.update("TSTUNIT-SEC1", ask="deploy with API_KEY=abc123secret now", status="token: sk-abcdefghijklmnopqrstu")
        self.assertNotIn("abc123secret", e["ask"])
        self.assertNotIn("sk-abcdefghijklmnopqrstu", e["status"])
        self.assertEqual(os.stat(presence.STORE).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(presence.STORE)).st_mode & 0o777, 0o700)
        presence.end("TSTUNIT-SEC1")

if __name__ == "__main__":
    unittest.main()
