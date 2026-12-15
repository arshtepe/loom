"""GitHub Copilot support: adapters/copilot.py (hook adapter) and adapters/install_copilot.py."""
from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import support
ROOT = support.LOOM
sys.path.insert(0, os.path.join(ROOT, "adapters"))


class Adapter(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        os.environ["LESSONS_HOOK_STATE_DIR"] = self.state
        self.addCleanup(os.environ.pop, "LESSONS_HOOK_STATE_DIR", None)
        import copilot
        self.c = importlib.reload(copilot)
        self.calls = []

    def fake(self, answers):
        def run(script, payload, event):
            self.calls.append((script, payload))
            return answers.get(script, (0, "", ""))
        return mock.patch.object(self.c, "run", run)

    def test_camel_case_payload_becomes_the_claude_code_shape(self):
        p = self.c.normalize({"sessionId": "s1", "toolName": "bash", "toolArgs": '{"command": "git push"}', "cwd": "/r"})
        self.assertEqual((p["session_id"], p["tool_name"], p["tool_input"]), ("s1", "Bash", {"command": "git push"}))
        p = self.c.normalize({"session_id": "s1", "tool_name": "replace_string_in_file", "tool_input": {"filePath": "/r/a.py"}})
        self.assertEqual((p["tool_name"], p["tool_input"]["file_path"]), ("Edit", "/r/a.py"))
        self.assertEqual(self.c.normalize({"tool_name": "Bash"})["tool_name"], "Bash", "Claude names pass through")

    def test_prompt_memories_arrive_after_the_next_tool_call_once(self):
        block = "## From memory, before you act\n\n- [abcd1234] do the thing"
        with self.fake({"user_prompt.py": (0, block + "\n", "")}):
            self.assertIsNone(self.c.handle("UserPromptSubmit", self.c.normalize({"session_id": "s1", "prompt": "deploy"})))
            first = self.c.handle("PostToolUse", self.c.normalize({"session_id": "s1", "tool_name": "view"}))
            again = self.c.handle("PostToolUse", self.c.normalize({"session_id": "s1", "tool_name": "view"}))
            other = self.c.handle("PostToolUse", self.c.normalize({"session_id": "s2", "tool_name": "view"}))
        self.assertIn("[abcd1234]", first["additionalContext"])
        self.assertEqual((again, other), (None, None))

    def test_a_held_action_is_denied_with_the_memory_as_the_reason(self):
        with self.fake({"path_guard.py": (2, "", "STOP: read memory 1a2b3c4d before pushing\n")}):
            out = self.c.handle("PreToolUse", self.c.normalize({"session_id": "s1", "toolName": "bash",
                                                                "toolArgs": {"command": "git push"}}))
        self.assertEqual(out, {"permissionDecision": "deny", "permissionDecisionReason": "STOP: read memory 1a2b3c4d before pushing"})

    def test_after_rules_from_the_guard_are_handed_over_after_the_call(self):
        ctx = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "rule after push"}})
        with self.fake({"path_guard.py": (0, ctx, "")}):
            self.assertIsNone(self.c.handle("PreToolUse", self.c.normalize({"session_id": "s1", "tool_name": "Bash",
                                                                            "tool_input": {"command": "git push"}})))
        self.assertEqual(self.c.handle("PostToolUse", {"session_id": "s1"}), {"additionalContext": "rule after push"})

    def test_reading_tools_skip_the_guard(self):
        with self.fake({}):
            self.assertIsNone(self.c.handle("PreToolUse", self.c.normalize({"session_id": "s1", "tool_name": "view"})))
        self.assertEqual(self.calls, [])

    def test_session_start_context_is_injected(self):
        with self.fake({"session_start.py": (0, "# Memories from past sessions\n", "")}):
            self.assertEqual(self.c.handle("SessionStart", self.c.normalize({"session_id": "s1", "source": "startup"})),
                             {"additionalContext": "# Memories from past sessions"})

    def test_long_context_is_cut_under_copilots_limit(self):
        self.c.keep("s1", "x\n" * 20000)
        self.assertLess(len(self.c.take("s1")), 10_000)

    def test_a_broken_hook_never_exits_non_zero(self):
        # Copilot denies the tool call when a preToolUse hook exits with anything but 0 or 2
        r = subprocess.run([sys.executable, os.path.join(ROOT, "adapters", "copilot.py"), "PreToolUse"], input="not json",
                           capture_output=True, text=True, env={**os.environ, "LESSONS_HOOK_STATE_DIR": self.state})
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_hooks_run_marked_as_copilot_through_the_loom(self):
        seen = {}

        def fake_dispatch(event, payload):
            seen.update(event=event, client=os.environ.get("MEMEX_CLIENT"))
            return 0, "", ""
        with mock.patch.object(self.c.hook, "dispatch", fake_dispatch):
            self.c.run("user_prompt.py", {"cwd": "/tmp"}, "UserPromptSubmit")
        self.assertEqual(seen, {"event": "UserPromptSubmit", "client": "copilot"},
                         "the server must not ask for the memory-picker agent")


class Installer(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        patch = mock.patch.dict(os.environ, {"COPILOT_HOME": os.path.join(self.home, ".copilot"), "HOME": self.home,
                                             "LOCALAPPDATA": os.path.join(self.home, "AppData")})
        patch.start()
        self.addCleanup(patch.stop)
        import install_copilot
        self.i = importlib.reload(install_copilot)
        self.jb = self.i.jetbrains_dir()

    def install(self, *argv):
        with mock.patch.object(sys, "argv", ["install_copilot.py", *argv]), redirect_stdout(io.StringIO()) as out:
            self.i.main()
        return out.getvalue()

    def read(self, *parts):
        with open(os.path.join(*parts)) as fh:
            return fh.read()

    def test_install_keeps_what_was_there_and_is_idempotent(self):
        home = os.environ["COPILOT_HOME"]
        os.makedirs(home)
        with open(os.path.join(home, "mcp-config.json"), "w") as fh:
            json.dump({"mcpServers": {"playwright": {"type": "local", "command": "npx"}}}, fh)
        with open(os.path.join(home, "copilot-instructions.md"), "w") as fh:
            fh.write("Use tabs.\n")
        self.install()
        self.install()
        cfg = json.loads(self.read(home, "mcp-config.json"))
        self.assertEqual(set(cfg["mcpServers"]), {"playwright", "lessons"})
        self.assertIn("mcp_server.py", cfg["mcpServers"]["lessons"]["args"][0])
        text = self.read(home, "copilot-instructions.md")
        self.assertTrue(text.startswith("Use tabs."))
        self.assertEqual(text.count(self.i.START), 1, "rerunning replaces the section, it does not add another")
        hooks = json.loads(self.read(home, "hooks", "memex.json"))
        self.assertEqual(set(hooks["hooks"]), set(self.i.EVENTS))
        self.assertIn("copilot.py", hooks["hooks"]["PreToolUse"][0]["bash"])
        self.assertTrue([f for f in os.listdir(home) if f.startswith("mcp-config.json.bak-memex-")], "backed up first")
        jb = json.loads(self.read(self.jb, "mcp.json"))
        self.assertEqual(jb["servers"]["lessons"]["type"], "stdio")
        self.assertIn(self.i.START, self.read(self.jb, "global-copilot-instructions.md"))
        self.assertNotIn("Bearer", json.dumps(cfg) + json.dumps(jb), "no token in any config file")

    def test_remove_takes_out_only_what_it_added(self):
        home = os.environ["COPILOT_HOME"]
        os.makedirs(home)
        with open(os.path.join(home, "copilot-instructions.md"), "w") as fh:
            fh.write("Use tabs.\n")
        with open(os.path.join(home, "mcp-config.json"), "w") as fh:
            json.dump({"mcpServers": {"playwright": {"command": "npx"}}}, fh)
        self.install()
        self.install("--remove")
        self.assertEqual(self.read(home, "copilot-instructions.md"), "Use tabs.\n")
        self.assertEqual(json.loads(self.read(home, "mcp-config.json"))["mcpServers"], {"playwright": {"command": "npx"}})
        self.assertFalse(os.path.exists(os.path.join(home, "hooks", "memex.json")))

    def test_someone_elses_lessons_server_is_left_alone(self):
        home = os.environ["COPILOT_HOME"]
        os.makedirs(home)
        theirs = {"mcpServers": {"lessons": {"type": "http", "url": "https://example.test/mcp"}}}
        with open(os.path.join(home, "mcp-config.json"), "w") as fh:
            json.dump(theirs, fh)
        self.assertIn("left alone", self.install())
        self.assertEqual(json.loads(self.read(home, "mcp-config.json")), theirs)

    def test_a_commented_jetbrains_template_is_read_and_kept_as_a_backup(self):
        os.makedirs(self.jb)
        template = ('{\n    "servers": {\n        // add your MCP servers configuration here.\n'
                    '        // "github": {"url": "https://api.githubcopilot.com/mcp/"},\n'
                    '        "keep": {"command": "x", "args": ["a//b", "/*not a comment*/"]},\n    }\n}\n')
        with open(os.path.join(self.jb, "mcp.json"), "w") as fh:
            fh.write(template)
        self.install()
        doc = json.loads(self.read(self.jb, "mcp.json"))
        self.assertEqual(doc["servers"]["keep"], {"command": "x", "args": ["a//b", "/*not a comment*/"]})
        self.assertIn("lessons", doc["servers"])
        backups = [f for f in os.listdir(self.jb) if f.startswith("mcp.json.bak-memex-")]
        self.assertEqual(self.read(self.jb, backups[0]), template)

    def test_check_reports_without_writing(self):
        out = self.install("--check")
        self.assertIn("missing or stale", out)
        self.assertFalse(os.path.exists(os.environ["COPILOT_HOME"]))


if __name__ == "__main__":
    unittest.main()
