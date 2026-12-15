"""tools/workspace.py scenarios: a throwaway repo, a temp config, scratch state."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class Workspace(unittest.TestCase):
    def test_scenarios(self):
        import tempfile
        p = subprocess.run([sys.executable, os.path.join(HERE, "workspace_scenarios.py")], capture_output=True, text=True,
                           timeout=300, env=dict(os.environ, LOOM_STATE_DIR=tempfile.mkdtemp(prefix="loom-ws-")))
        self.assertEqual(p.returncode, 0, p.stdout[-3000:] + p.stderr[-2000:])
        self.assertIn("ALL OK", p.stdout)


if __name__ == "__main__":
    unittest.main()
