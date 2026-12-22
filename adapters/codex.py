#!/usr/bin/env python3
"""OpenAI Codex hooks (Codex CLI, the Codex app and IDE extension, which share ~/.codex) through loom's
hook (../hook.py: memory and session coordination).

Codex hooks follow Claude Code's contract (learn.chatgpt.com/docs/hooks, read 2026-12-14): the same event names and
payload fields, plain stdout of SessionStart and UserPromptSubmit becomes context, and PreToolUse honours
hookSpecificOutput.permissionDecision and exit 2 with the reason on stderr. So this only adjusts the input and runs
the event through hook.py, passing its stdout, stderr and exit code straight through:

    python3 adapters/codex.py session_start.py      # adapters/install_codex.py writes these into ~/.codex/hooks.json

(The argument names the memex hook the entry used to run; it picks the event, so installed entries keep working.)

- MEMEX_CLIENT=codex: the server never asks this session to spawn the memory-picker agent, which Codex lacks.
- transcript_path is dropped: the memex hooks read Claude Code transcripts, and Codex's format differs (and is
  documented as unstable).
- apply_patch becomes Edit on the patched file, so path locks and rules about files apply to Codex's edits too.

Like adapters/copilot.py it never fails a tool call by accident: any error here lets the call go ahead.
"""
from __future__ import annotations  # hooks may run under macOS system python 3.9

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hook  # noqa: E402

EVENTS = {"session_start.py": "SessionStart", "user_prompt.py": "UserPromptSubmit", "path_guard.py": "PreToolUse",
          "session_end.py": "SessionEnd"}
PATCH_FILE = re.compile(r"^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+?)\s*$", re.M)


def adapt(payload: dict) -> dict:
    p = dict(payload)
    p.pop("transcript_path", None)
    if p.get("tool_name") == "apply_patch":
        args = p.get("tool_input")
        patch = args if isinstance(args, str) else (args or {}).get("input") or (args or {}).get("patch") or json.dumps(args)
        files = PATCH_FILE.findall(str(patch))
        p["tool_name"] = "Edit"
        cwd = p.get("cwd") or os.getcwd()
        # every file the patch touches (moves included): the guard checks each, not only the first
        p["tool_input"] = {"file_path": os.path.join(cwd, files[0]) if files else "",
                           "patch_files": [os.path.join(cwd, f) for f in files]}
    return p


def main() -> int:
    event = EVENTS.get(sys.argv[1] if len(sys.argv) > 1 else "")
    if not event:
        return 0
    try:
        payload = adapt(json.loads(sys.stdin.read()))
        os.environ.update(MEMEX_CLIENT="codex", CLAUDE_PROJECT_DIR=str(payload.get("cwd") or ""))
        code, out, err = hook.dispatch(event, payload)
    except Exception:  # noqa: BLE001  unreadable input or a broken hook: do nothing rather than block
        return 0
    sys.stdout.write(out)
    sys.stderr.write(err)
    return 2 if code == 2 else 0


if __name__ == "__main__":
    from loom import env
    env.utf8_stdio()
    raise SystemExit(main())
