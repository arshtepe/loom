"""The command-line tools."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

from support import LOOM


class ResourceCli(unittest.TestCase):
    """resources/resource.py: argument handling that needs no server."""

    def run_cli(self, *args):
        return subprocess.run([sys.executable, os.path.join(LOOM, "tools", "resource.py"), *args], capture_output=True,
                              text=True, timeout=20, env=dict(os.environ, LESSONS_SERVER="http://127.0.0.1:9"))

    def test_run_needs_a_command(self):
        p = self.run_cli("run", "gpu", "--session", "TSTUNIT-CLI1")
        self.assertEqual(p.returncode, 2)
        self.assertIn("run needs a command after --", p.stderr)

    def test_options_after_the_resource_are_options_not_the_command(self):
        # 2026-09-11: argparse REMAINDER took "--session ..." as the command to run
        p = self.run_cli("run", "gpu", "--session", "TSTUNIT-CLI1", "--wait", "0")
        self.assertIn("run needs a command after --", p.stderr)

    def test_status_needs_no_server(self):
        p = self.run_cli("status")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_run_takes_and_gives_back_the_resource(self):
        p = self.run_cli("run", "gpu", "--session", "TSTUNIT-CLI2", "--", sys.executable, "-c", "print('job ran')")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("job ran", p.stdout)
        self.assertIn("gpu: 0/1 in use", self.run_cli("status", "gpu").stdout)


if __name__ == "__main__":
    unittest.main()
