#!/usr/bin/env python3
"""GitHub Copilot hooks (Copilot CLI and VS Code's Copilot agent) through loom's hook (../hook.py: memory and
session coordination).

adapters/install_copilot.py registers this file in ~/.copilot/hooks/memex.json under PascalCase event names, which makes
Copilot send the Claude Code payload shape (session_id, cwd, prompt, tool_name, tool_input) and Claude tool names.
Each call runs the event through hook.py and turns its answer into what Copilot honours
(docs.github.com/en/copilot/reference/hooks-reference, read 2026-12-14):

    SessionStart      session_start.py             stdout          -> {"additionalContext": ...}
    UserPromptSubmit  user_prompt.py               stdout          -> kept for the next PostToolUse (Copilot drops
                                                                       any output of a prompt hook)
    PreToolUse        path_guard.py                exit 2 + stderr -> {"permissionDecision": "deny", ...}
                                                   context JSON    -> kept for the next PostToolUse
    PostToolUse       (nothing to run)             kept context    -> {"additionalContext": ...}
    SessionEnd        session_end.py               (no output)

So a prompt's memories reach the agent right after its first tool call, not before it starts; the instructions
installed with this (copilot-instructions.md) ask it to call lessons_recall first. MEMEX_CLIENT=copilot tells the
server never to ask this session to spawn the memory-picker agent, which Copilot does not have.

Copilot denies a tool call when a preToolUse hook fails (any exit other than 0 and 2), so this file never exits
non-zero by accident: every error is swallowed and the call goes ahead, as it does in Claude Code.
"""
from __future__ import annotations  # hooks may run under macOS system python 3.9

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import hook  # noqa: E402

STATE = os.path.join(os.environ.get("LESSONS_HOOK_STATE_DIR") or os.path.join(ROOT, "state"), "copilot")
MAX_CONTEXT = 9000          # Copilot caps postToolUse additionalContext at 10 KB
# Copilot names (CLI and VS Code) for the tools the path guard looks at, when they arrive unmapped
TOOLS = {"bash": "Bash", "shell": "Bash", "powershell": "Bash", "run_in_terminal": "Bash", "edit": "Edit",
         "str_replace_editor": "Edit", "replace_string_in_file": "Edit", "insert_edit_into_file": "Edit",
         "apply_patch": "Edit", "create": "Write", "create_file": "Write", "task": "Agent"}
CAMEL = {"sessionId": "session_id", "toolName": "tool_name", "toolArgs": "tool_input", "transcriptPath": "transcript_path",
         "hookEventName": "hook_event_name", "initialPrompt": "initial_prompt"}


def normalize(payload: dict) -> dict:
    """The Claude Code shape the memex hooks read, whichever shape Copilot sent."""
    p = {CAMEL.get(k, k): v for k, v in payload.items()}
    args = p.get("tool_input")
    if isinstance(args, str):               # some clients send the arguments as a JSON string
        try:
            args = json.loads(args)
        except ValueError:
            args = {"command": args}
    args = dict(args) if isinstance(args, dict) else {}
    if "file_path" not in args:
        for k in ("path", "filePath", "file"):
            if isinstance(args.get(k), str):
                args["file_path"] = args[k]
                break
    p["tool_input"] = args
    tool = str(p.get("tool_name") or "")
    if tool.lower() == "apply_patch":         # every file a patch touches, as the Codex adapter does
        import codex
        body = args.get("input") or args.get("patch") or ""
        files = codex.PATCH_FILE.findall(str(body))
        cwd = str(p.get("cwd") or os.getcwd())
        args["patch_files"] = [os.path.join(cwd, f) for f in files]
        args.setdefault("file_path", args["patch_files"][0] if files else "")
    p["tool_name"] = TOOLS.get(tool, TOOLS.get(tool.lower(), tool))
    p["session_id"] = str(p.get("session_id") or "")
    p.setdefault("cwd", os.getcwd())
    return p


def run(script: str, payload: dict, event: str) -> tuple[int, str, str]:
    """The event through hook.py (memory and coordination). `script` names the memex hook this used to run."""
    os.environ.update(MEMEX_CLIENT="copilot", CLAUDE_PROJECT_DIR=str(payload.get("cwd") or ""))
    return hook.dispatch(event, payload)


def _pending(sess: str) -> str:
    return os.path.join(STATE, re.sub(r"[^A-Za-z0-9_.-]", "_", sess or "none")[:80] + ".md")


def keep(sess: str, text: str) -> None:
    """Context to hand over at the session's next PostToolUse."""
    if not text.strip():
        return
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    with open(_pending(sess), "a", encoding="utf-8") as fh:
        fh.write(text.strip() + "\n\n")


def take(sess: str) -> str:
    path = _pending(sess)
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read().strip()
        os.remove(path)
    except OSError:
        return ""
    if len(text) > MAX_CONTEXT:
        text = text[:MAX_CONTEXT].rsplit("\n", 1)[0] + "\n\n(cut to fit Copilot's limit; lessons_recall finds the rest)"
    return text


def context_of(stdout: str) -> str:
    """additionalContext from a hook's JSON answer, or its plain text."""
    out = stdout.strip()
    if out.startswith("{"):
        try:
            doc = json.loads(out)
            return str((doc.get("hookSpecificOutput") or {}).get("additionalContext") or doc.get("additionalContext") or "")
        except ValueError:
            pass
    return out


def handle(event: str, payload: dict) -> dict | None:
    sess = payload["session_id"]
    if event == "SessionStart":
        _, out, _ = run("session_start.py", payload, event)
        text = context_of(out)
        return {"additionalContext": text} if text else None
    if event == "UserPromptSubmit":
        _, out, _ = run("user_prompt.py", payload, event)
        keep(sess, context_of(out))
        return None
    if event == "PreToolUse":
        if payload["tool_name"] not in ("Bash", "Edit", "Write", "MultiEdit", "NotebookEdit"):
            return None
        code, out, err = run("path_guard.py", payload, event)
        if code == 2:
            return {"permissionDecision": "deny",
                    "permissionDecisionReason": err.strip() or "memex: held before this action; read the memory first"}
        keep(sess, context_of(out))
        return None
    if event == "PostToolUse":
        text = take(sess)
        return {"additionalContext": text} if text else None
    if event == "SessionEnd":
        run("session_end.py", payload, event)
        take(sess)                          # nothing is delivered after the end
        return None
    return None


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        payload = normalize(json.load(sys.stdin))
        answer = handle(event, payload)
    except Exception:  # noqa: BLE001  a broken hook must never deny a tool call (see the module docstring)
        answer = None
    if answer:
        sys.stdout.write(json.dumps(answer))
    return 0


if __name__ == "__main__":
    from loom import env
    env.utf8_stdio()
    raise SystemExit(main())
