"""OpenAI Codex support: adapters/codex.py (hook wrapper) and adapters/install_codex.py."""
from __future__ import annotations

import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import support
ROOT = support.LOOM
sys.path.insert(0, os.path.join(ROOT, "adapters"))
import codex  # noqa: E402


class Wrapper(unittest.TestCase):
    def test_apply_patch_becomes_an_edit_of_the_patched_file(self):
        patch = "*** Begin Patch\n*** Update File: src/app.py\n@@\n-a\n+b\n*** Add File: docs/new.md\n+x\n*** End Patch\n"
        p = codex.adapt({"tool_name": "apply_patch", "tool_input": {"input": patch}, "cwd": "/r", "transcript_path": "/t"})
        self.assertEqual((p["tool_name"], p["tool_input"]["file_path"]), ("Edit", "/r/src/app.py"))
        self.assertEqual(p["tool_input"]["patch_files"], ["/r/src/app.py", "/r/docs/new.md"])
        self.assertNotIn("transcript_path", p, "Codex transcripts are not Claude Code's; the hooks must not parse them")

    def test_shell_calls_pass_unchanged(self):
        p = codex.adapt({"tool_name": "Bash", "tool_input": {"command": "git push"}, "session_id": "s"})
        self.assertEqual((p["tool_name"], p["tool_input"]), ("Bash", {"command": "git push"}))

    def run_main(self, script, stdin, answer=(0, "", "")):
        seen = {}

        def fake_dispatch(event, payload):
            seen.update(event=event, payload=payload, client=os.environ.get("MEMEX_CLIENT"))
            if isinstance(answer, Exception):
                raise answer
            return answer
        with mock.patch.object(codex.hook, "dispatch", fake_dispatch), mock.patch.object(sys, "argv", ["codex.py", script]), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)), redirect_stdout(io.StringIO()) as out:
            code = codex.main()
        return code, out.getvalue(), seen

    def test_the_hook_name_picks_the_event_and_answers_pass_straight_through(self):
        code, _, seen = self.run_main("path_guard.py", json.dumps({"tool_name": "apply_patch", "tool_input": "*** Update File: a\n"}),
                                      (2, "", "STOP"))
        self.assertEqual((code, seen["event"], seen["client"], seen["payload"]["tool_name"]), (2, "PreToolUse", "codex", "Edit"))
        code, out, seen = self.run_main("user_prompt.py", "{}", (0, "## From memory\n- [abcd1234] x", ""))
        self.assertEqual((code, out, seen["event"]), (0, "## From memory\n- [abcd1234] x", "UserPromptSubmit"))

    def test_a_crashing_hook_or_bad_input_never_blocks(self):
        self.assertEqual(self.run_main("path_guard.py", "{}", RuntimeError("boom"))[0], 0)
        self.assertEqual(self.run_main("path_guard.py", "not json")[0], 0)
        self.assertEqual(self.run_main("rm_everything.py", "{}")[0], 0, "only the four memex hook names map to events")


class Installer(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        patch = mock.patch.dict(os.environ, {"CODEX_HOME": self.home})
        patch.start()
        self.addCleanup(patch.stop)
        import install_codex
        self.i = importlib.reload(install_codex)

    def install(self, *argv):
        with mock.patch.object(sys, "argv", ["install_codex.py", *argv]), redirect_stdout(io.StringIO()) as out:
            self.i.main()
        return out.getvalue()

    def read(self, name):
        with open(os.path.join(self.home, name)) as fh:
            return fh.read()

    def test_install_keeps_other_hooks_config_and_instructions_and_is_idempotent(self):
        other = {"hooks": {"PreToolUse": [{"matcher": "^Bash$", "hooks": [{"type": "command", "command": "mine.sh"}]}]}}
        with open(os.path.join(self.home, "hooks.json"), "w") as fh:
            json.dump(other, fh)
        with open(os.path.join(self.home, "config.toml"), "w") as fh:
            fh.write('model = "gpt-6-luna"\n\n[projects."/r"]\ntrust_level = "trusted"\n')
        with open(os.path.join(self.home, "AGENTS.md"), "w") as fh:
            fh.write("Be brief.\n")
        self.install()
        self.install()
        hooks = json.loads(self.read("hooks.json"))["hooks"]
        self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit", "PreToolUse", "SessionEnd"})
        self.assertEqual(len(hooks["PreToolUse"]), 2, "the user's own hook stays, ours is added once")
        self.assertIn("codex.py", hooks["UserPromptSubmit"][0]["hooks"][0]["command"])
        toml = self.read("config.toml")
        self.assertTrue(toml.startswith('model = "gpt-6-luna"'))
        self.assertEqual(toml.count("[mcp_servers.lessons]"), 1)
        self.assertIn("mcp_server.py", toml)
        self.assertEqual(self.read("AGENTS.md").count(self.i.START), 1)
        self.assertTrue(self.read("AGENTS.md").startswith("Be brief."))
        self.assertNotIn("Bearer", toml)

    def test_the_toml_block_parses(self):
        self.install()
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib needs Python 3.11")
        cfg = tomllib.loads(self.read("config.toml"))
        self.assertEqual(cfg["mcp_servers"]["lessons"]["args"][0], os.path.join(ROOT, "mcp_server.py"))

    def test_remove_restores_what_was_there(self):
        with open(os.path.join(self.home, "config.toml"), "w") as fh:
            fh.write('model = "x"\n')
        with open(os.path.join(self.home, "AGENTS.md"), "w") as fh:
            fh.write("Be brief.\n")
        self.install()
        self.install("--remove")
        self.assertEqual(self.read("config.toml"), 'model = "x"\n')
        self.assertEqual(self.read("AGENTS.md"), "Be brief.\n")
        self.assertFalse(os.path.exists(os.path.join(self.home, "hooks.json")))

    def test_another_lessons_server_is_left_alone(self):
        with open(os.path.join(self.home, "config.toml"), "w") as fh:
            fh.write('[mcp_servers.lessons]\nurl = "https://example.test/mcp"\n')
        self.assertIn("left alone", self.install())
        self.assertEqual(self.read("config.toml"), '[mcp_servers.lessons]\nurl = "https://example.test/mcp"\n')

    def test_an_override_file_in_use_gets_the_section(self):
        with open(os.path.join(self.home, "AGENTS.override.md"), "w") as fh:
            fh.write("Override rules.\n")
        self.install()
        self.assertIn(self.i.START, self.read("AGENTS.override.md"))


if __name__ == "__main__":
    unittest.main()
