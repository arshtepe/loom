"""Google Antigravity support: adapters/antigravity.py (hook translation) and adapters/install_antigravity.py."""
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
import antigravity as ag  # noqa: E402

CONV = "11111111-2222-4333-8444-555555555555"


def payload(event, **extra):
    return {"conversationId": CONV, "workspacePaths": ["/repo"], "cwd": "/repo", "transcriptPath": "/t.jsonl",
            "modelName": "auto", "lastUserInput": "fix the test", "hookEventName": event, **extra}


class Translation(unittest.TestCase):
    def setUp(self):
        state = tempfile.mkdtemp()
        p = mock.patch.object(ag, "STATE", state)
        p.start()
        self.addCleanup(p.stop)
        self.calls = []
        self.answers = {}

    def fake_run(self, event, p):
        self.calls.append((event, p, ))
        return self.answers.get(event, (0, "", ""))

    def handle(self, event, p):
        with mock.patch.object(ag, "run", self.fake_run):
            answer = ag.handle(event, p)
        json.dumps(answer)                  # always plain JSON
        return answer

    def test_session_start_injects_the_start_block_as_a_system_message(self):
        self.answers["SessionStart"] = (0, "# Memories from past sessions\n- [abcd1234] rule", "")
        answer = self.handle("SessionStart", payload("SessionStart"))
        self.assertEqual(answer, {"injectSteps": [{"systemMessage": {"systemMessage": "# Memories from past sessions\n- [abcd1234] rule"}}]})
        event, p = self.calls[0]
        self.assertEqual((event, p["session_id"], p["cwd"], p["source"]), ("SessionStart", CONV, "/repo", "startup"))
        self.assertNotIn("transcript_path", p, "Antigravity transcripts are not Claude Code's")

    def test_the_first_model_call_of_a_turn_is_the_prompt_hook(self):
        self.answers["UserPromptSubmit"] = (0, json.dumps({"hookSpecificOutput": {"additionalContext": "## From memory\nx"}}), "")
        answer = self.handle("PreInvocation", payload("PreInvocation", invocationNum=0, initialNumSteps=4))
        self.assertEqual(answer["injectSteps"][0]["systemMessage"]["systemMessage"], "## From memory\nx")
        self.assertEqual((self.calls[0][0], self.calls[0][1]["prompt"]), ("UserPromptSubmit", "fix the test"))

    def test_later_model_calls_run_nothing_and_answer_empty(self):
        self.assertEqual(self.handle("PreInvocation", payload("PreInvocation", invocationNum=3)), {})
        self.assertEqual(self.calls, [], "PreInvocation runs before every model call; only the first asks memory")

    def test_a_refused_prompt_stops_the_turn_with_the_message(self):
        self.answers["UserPromptSubmit"] = (2, "", "not now")
        answer = self.handle("PreInvocation", payload("PreInvocation", invocationNum=0))
        self.assertEqual(answer, {"injectSteps": [{"errorMessage": {"userMessage": "not now"}}], "terminationBehavior": "terminate"})

    def test_run_command_is_a_bash_call_in_the_command_directory(self):
        call = {"id": "toolu_01", "name": "run_command", "args": {"CommandLine": "git push", "Cwd": "/repo/sub"}}
        self.assertEqual(self.handle("PreToolUse", payload("PreToolUse", toolCall=call)), {})
        event, p = self.calls[0]
        self.assertEqual((event, p["tool_name"], p["tool_input"], p["cwd"], p["tool_use_id"]),
                         ("PreToolUse", "Bash", {"command": "git push"}, "/repo/sub", "toolu_01"))

    def test_file_tools_become_write_or_edit_of_the_target(self):
        for name, want in (("write_to_file", "Write"), ("replace_file_content", "Edit"), ("multi_replace_file_content", "Edit")):
            self.calls.clear()
            self.handle("PreToolUse", payload("PreToolUse", toolCall={"name": name, "args": {"TargetFile": "src/a.py"}}))
            self.assertEqual((self.calls[0][1]["tool_name"], self.calls[0][1]["tool_input"]["file_path"]), (want, "/repo/src/a.py"))

    def test_the_app_file_tools_with_a_path_argument_count_too(self):
        for name, want in (("write_file", "Write"), ("create_file", "Write"), ("edit_file", "Edit"), ("delete_file", "Edit")):
            self.calls.clear()
            self.handle("PreToolUse", payload("PreToolUse", toolCall={"name": name, "args": {"Path": "/repo/b.py"}}))
            self.assertEqual((self.calls[0][1]["tool_name"], self.calls[0][1]["tool_input"]["file_path"]), (want, "/repo/b.py"))

    def test_a_patch_names_every_file_it_touches(self):
        patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n-a\n+b\n*** Add File: docs/n.md\n+x\n*** End Patch\n"
        self.handle("PreToolUse", payload("PreToolUse", toolCall={"name": "apply_patch", "args": {"Patch": patch}}))
        self.assertEqual(self.calls[0][1]["tool_input"], {"file_path": "/repo/src/a.py",
                                                          "patch_files": ["/repo/src/a.py", "/repo/docs/n.md"]})

    def test_reading_tools_never_reach_the_hooks(self):
        for call in ({"name": "view_file", "args": {"AbsolutePath": "/repo/a"}}, {"name": "grep_search", "args": {}},
                     {"name": "read_file", "args": {"Path": "/repo/a", "StartLine": 1}},
                     {"name": "call_mcp_tool", "args": {"ServerName": "lessons", "ToolName": "lesson_record"}},
                     {"name": "update_focus", "args": {"focus": "x"}}, {"name": "list_plugin_accounts", "args": {}},
                     {"name": "run_command", "args": "not json"}):
            self.assertEqual(self.handle("PreToolUse", payload("PreToolUse", toolCall=call)), {})
        self.assertEqual([c for c in self.calls if c[1]["tool_name"] != "Bash"], [])

    def test_a_stop_is_a_deny_with_the_reason_and_an_ask_stays_an_ask(self):
        call = {"name": "run_command", "args": {"CommandLine": "git push --force"}}
        self.answers["PreToolUse"] = (2, "", "Rule before a push: ...")
        self.assertEqual(self.handle("PreToolUse", payload("PreToolUse", toolCall=call)),
                         {"decision": "deny", "reason": "Rule before a push: ..."})
        self.answers["PreToolUse"] = (0, json.dumps({"hookSpecificOutput": {"permissionDecision": "ask",
                                                                            "permissionDecisionReason": "check first"}}), "")
        self.assertEqual(self.handle("PreToolUse", payload("PreToolUse", toolCall=call)), {"decision": "ask", "reason": "check first"})

    def test_never_an_explicit_allow(self):
        call = {"name": "run_command", "args": {"CommandLine": "ls"}}
        self.answers["PreToolUse"] = (0, json.dumps({"hookSpecificOutput": {"permissionDecision": "allow"}}), "")
        self.assertEqual(self.handle("PreToolUse", payload("PreToolUse", toolCall=call)), {},
                         "an allow would skip Antigravity's own approval settings")

    def test_context_at_an_action_arrives_at_the_next_model_call(self):
        call = {"name": "run_command", "args": {"CommandLine": "gcloud run deploy"}}
        self.answers["PreToolUse"] = (0, json.dumps({"hookSpecificOutput": {"additionalContext": "Memory for what you just did: X"}}), "")
        self.assertEqual(self.handle("PreToolUse", payload("PreToolUse", toolCall=call)), {})
        answer = self.handle("PreInvocation", payload("PreInvocation", invocationNum=2))
        self.assertEqual(answer["injectSteps"][0]["systemMessage"]["systemMessage"], "Memory for what you just did: X")
        self.assertEqual(self.handle("PreInvocation", payload("PreInvocation", invocationNum=3)), {}, "handed over once")

    def test_oversized_context_is_cut(self):
        self.answers["SessionStart"] = (0, "x\n" * 20000, "")
        text = self.handle("SessionStart", payload("SessionStart"))["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertLessEqual(len(text), ag.MAX_INJECT + 100)


class Main(unittest.TestCase):
    def setUp(self):
        state = tempfile.mkdtemp()
        p = mock.patch.object(ag, "STATE", state)
        p.start()
        self.addCleanup(p.stop)
        self.state = state

    def main(self, event, stdin, dispatch=None):
        seen = {}

        def fake_dispatch(ev, p):
            seen.update(event=ev, payload=p, client=os.environ.get("MEMEX_CLIENT"))
            if isinstance(dispatch, Exception):
                raise dispatch
            return dispatch or (0, "", "")
        import hook
        with mock.patch.object(hook, "dispatch", fake_dispatch), mock.patch.object(sys, "argv", ["antigravity.py", event]), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)), redirect_stdout(io.StringIO()) as out:
            code = ag.main()
        return code, out.getvalue(), seen

    def test_the_client_is_antigravity_and_stdout_is_always_json(self):
        code, out, seen = self.main("SessionStart", json.dumps(payload("SessionStart")), (0, "hello", ""))
        self.assertEqual((code, seen["client"], seen["payload"]["hook_event_name"]), (0, "antigravity", "SessionStart"))
        self.assertEqual(json.loads(out)["injectSteps"][0]["systemMessage"]["systemMessage"], "hello")

    def test_a_crashing_hook_or_bad_input_answers_empty_and_exits_zero(self):
        call = {"name": "run_command", "args": {"CommandLine": "git push"}}
        self.assertEqual(self.main("PreToolUse", json.dumps(payload("PreToolUse", toolCall=call)), RuntimeError("boom"))[:2], (0, "{}"))
        self.assertEqual(self.main("PreToolUse", "not json")[:2], (0, "{}"))
        self.assertEqual(self.main("Stop", json.dumps(payload("Stop")))[:2], (0, "{}"))

    def test_the_shape_log_has_keys_and_names_but_no_values(self):
        call = {"name": "run_command", "args": {"CommandLine": "echo secret-value-123"}}
        self.main("PreToolUse", json.dumps(payload("PreToolUse", toolCall=call)))
        with open(os.path.join(self.state, "payloads.jsonl")) as fh:
            text = fh.read()
        row = json.loads(text.splitlines()[-1])
        self.assertEqual((row["event"], row["tool"], row["arg_keys"]), ("PreToolUse", "run_command", ["CommandLine"]))
        for value in ("secret-value-123", "fix the test", CONV, "/repo"):
            self.assertNotIn(value, text)


class Installer(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        p = mock.patch.dict(os.environ, {"LOOM_ANTIGRAVITY_DIR": self.home})
        p.start()
        self.addCleanup(p.stop)
        import install_antigravity
        self.i = importlib.reload(install_antigravity)
        self.pdir = os.path.join(self.home, "plugins", "loom")

    def install(self, *argv):
        with mock.patch.object(sys, "argv", ["install_antigravity.py", *argv]), redirect_stdout(io.StringIO()) as out:
            self.i.main()
        return out.getvalue()

    def read(self, rel):
        with open(os.path.join(self.pdir, rel)) as fh:
            return fh.read()

    def test_install_writes_a_plugin_in_antigravitys_format_and_is_idempotent(self):
        self.assertIn("written", self.install())
        self.assertIn("current", self.install())
        hooks = json.loads(self.read("hooks.json"))["loom"]
        self.assertEqual(set(hooks), {"SessionStart", "PreInvocation", "PreToolUse"})
        self.assertIn("adapters/antigravity.py\" SessionStart", hooks["SessionStart"][0]["command"])
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "*", "tool events need the matcher/hooks wrapper")
        self.assertIn("hooks", hooks["PreToolUse"][0])
        server = json.loads(self.read("mcp_config.json"))["mcpServers"]["lessons"]
        self.assertEqual(server["args"], [os.path.join(ROOT, "mcp_server.py")])
        self.assertNotIn("Bearer", self.read("mcp_config.json"))
        self.assertEqual(json.loads(self.read("plugin.json"))["name"], "loom")
        self.assertIn("lessons_recall", self.read(os.path.join("rules", "AGENTS.md")))

    def test_remove_takes_out_the_plugin_and_only_it(self):
        os.makedirs(os.path.join(self.home, "plugins", "mine"))
        self.install()
        self.install("--remove")
        self.assertFalse(os.path.exists(self.pdir))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "plugins", "mine")))

    def test_another_plugin_called_loom_is_left_alone(self):
        os.makedirs(self.pdir)
        with open(os.path.join(self.pdir, "plugin.json"), "w") as fh:
            fh.write('{"name": "loom"}')
        self.assertIn("left alone", self.install())
        self.assertIn("left alone", self.install("--remove"))
        self.assertTrue(os.path.exists(os.path.join(self.pdir, "plugin.json")))
        self.assertFalse(os.path.exists(os.path.join(self.pdir, "hooks.json")))

    def test_a_lessons_server_already_in_the_global_config_wins(self):
        with open(os.path.join(self.home, "mcp_config.json"), "w") as fh:
            json.dump({"mcpServers": {"lessons": {"url": "https://example.test/mcp"}}}, fh)
        self.assertIn("left alone", self.install())
        self.assertFalse(os.path.exists(os.path.join(self.pdir, "mcp_config.json")))
        self.assertTrue(os.path.exists(os.path.join(self.pdir, "hooks.json")))

    def test_broken_antigravity_files_do_not_stop_it_and_a_switched_off_plugin_is_reported(self):
        with open(os.path.join(self.home, "mcp_config.json"), "w") as fh:
            fh.write("")
        with open(os.path.join(self.home, "config.json"), "w") as fh:
            json.dump({"plugins": {"loom": {"enabled": False}}}, fh)
        out = self.install()
        self.assertIn("switched off", out)
        self.assertIn("switched off", self.install("--check"))


if __name__ == "__main__":
    unittest.main()
