"""mcp_server.py: its own tools answer from local state; memory tools are forwarded, and fail clearly when memex is
not answering."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

import support


def talk(*msgs) -> dict:
    p = subprocess.run([sys.executable, os.path.join(support.LOOM, "mcp_server.py")],
                       input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, LESSONS_SERVER="http://127.0.0.1:9", MEMEX_BRIDGE_TIMEOUT="2"))
    return {d["id"]: d for d in map(json.loads, p.stdout.splitlines())}


class Server(unittest.TestCase):
    def test_own_tools_work_while_memory_is_down(self):
        out = talk({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                   {"jsonrpc": "2.0", "method": "notifications/initialized"},
                   {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                   {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "status_set", "arguments": {"session": "TSTMCP-0001", "text": "testing"}}},
                   {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "lessons_recall", "arguments": {}}})
        self.assertEqual(out[1]["result"]["serverInfo"]["name"], "loom")
        names = [t["name"] for t in out[2]["result"]["tools"]]
        self.assertIn("path_lock", names)
        self.assertIn("Status set: TSTMCP-0", out[3]["result"]["content"][0]["text"])
        self.assertRegex(out[4]["error"]["message"], "unreachable|no memex checkout")

    def test_unknown_arguments_are_dropped_not_fatal(self):
        out = talk({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "sessions_active", "arguments": {"extra": 1}}})
        self.assertFalse(out[1]["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
