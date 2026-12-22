#!/usr/bin/env python3
"""Google Antigravity hooks (the Antigravity app, its IDE and CLI, which share ~/.gemini/config) through loom's hook
(../hook.py: memory and session coordination).

adapters/install_antigravity.py installs a plugin, ~/.gemini/config/plugins/loom/, whose hooks.json runs this file:

    python3 adapters/antigravity.py <Event>

Antigravity's hooks are its own contract, not Claude Code's (its built-in skill agy-customizations, docs/hooks.md,
read 2026-12-21 from Antigravity 2.42): camelCase payloads (conversationId, toolCall {name, args}, lastUserInput), a
strict JSON answer on stdout, and no exit-code protocol. So each event is translated both ways:

    SessionStart     session_start.py + the board  -> {"injectSteps": [{"systemMessage": ...}]}
    PreInvocation    runs before EVERY model call: at invocationNum 0 (a new user message) it is UserPromptSubmit
                     with lastUserInput as the prompt; every call also hands over context kept since the last one
    PreToolUse       run_command -> Bash; a file-changing tool (by name: write_file, edit_file, write_to_file,
                     replace_file_content, apply_patch, ...) -> Write or Edit of its Path / TargetFile;
                     a stop (exit 2, or permissionDecision deny/ask) -> {"decision": "deny"|"ask", "reason": ...};
                     context at the action is kept for the next PreInvocation, as Antigravity cannot add it here

No SessionEnd exists in Antigravity: the session's board line ages out instead, and no handoff is written (the
handoff reads Claude Code transcripts, as do the Stop checks, which are not run). transcriptPath is dropped for the
same reason. MEMEX_CLIENT=antigravity: the server never asks this session to spawn the memory-picker agent.

This never answers "allow": Antigravity documents a missing decision as allow, and every hook that fails is treated
the same way, so no answer leaves the user's own approval settings in charge. Any error here answers {} and exits 0.

Each call adds one line to state/antigravity/payloads.jsonl with the event, tool name and argument KEYS only (no
values), so a new tool name or payload field shows up without guessing; the file keeps its last 500 lines.
"""
from __future__ import annotations  # hooks may run under macOS system python 3.9

import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(os.environ.get("LESSONS_HOOK_STATE_DIR") or os.path.join(ROOT, "state"), "antigravity")
MAX_INJECT = 20000
SHELL = {"run_command", "shell_exec"}
WRITE = {"write_to_file", "write_file", "create_file"}
# File tools change names between Antigravity's surfaces: its docs and the IDE use write_to_file /
# replace_file_content with TargetFile, while the 2.42 app was seen calling read_file with Path (2026-12-21). So a
# tool counts as a file change by its name, and its file comes from whichever path key it has.
WRITING = re.compile(r"write|edit|replace|create|delete|remove|move|rename|patch|insert")
READING = re.compile(r"^(read|view|list|grep|find|search|get)_")
PATH_KEYS = ("TargetFile", "Path", "AbsolutePath", "FilePath", "File", "file_path", "path")
PATCH_FILE = re.compile(r"^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+?)\s*$", re.M)
SHAPES_KEEP = 500


def _file(sess: str) -> str:
    return os.path.join(STATE, re.sub(r"[^A-Za-z0-9_.-]", "_", sess or "none")[:80] + ".md")


def keep(sess: str, text: str) -> None:
    """Context to hand over at the conversation's next model call."""
    if not text.strip():
        return
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    with open(_file(sess), "a", encoding="utf-8") as fh:
        fh.write(text.strip() + "\n\n")


def take(sess: str) -> str:
    try:
        with open(_file(sess), encoding="utf-8") as fh:
            text = fh.read().strip()
        os.remove(_file(sess))
    except OSError:
        return ""
    return text


def context_of(stdout: str) -> str:
    """additionalContext from a hook's JSON answer, or its plain text."""
    out = (stdout or "").strip()
    if out.startswith("{"):
        try:
            doc = json.loads(out)
            return str((doc.get("hookSpecificOutput") or {}).get("additionalContext") or doc.get("additionalContext") or "")
        except ValueError:
            pass
    return out


def inject(*texts: str) -> dict:
    text = "\n\n".join(t.strip() for t in texts if t and t.strip())
    if not text:
        return {}
    if len(text) > MAX_INJECT:
        text = text[:MAX_INJECT].rsplit("\n", 1)[0] + "\n\n(cut to fit; lessons_recall finds the rest)"
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}


def common(p: dict) -> dict:
    """The Claude Code fields every memex hook reads."""
    ws = p.get("workspacePaths") or []
    cwd = str(p.get("cwd") or (ws[0] if ws else "") or os.getcwd())
    return {"session_id": str(p.get("conversationId") or ""), "cwd": cwd}


def tool_call(p: dict) -> dict | None:
    """The Claude Code PreToolUse payload for a tool the memory and coordination hooks look at, or None."""
    call = p.get("toolCall") or {}
    name = str(call.get("name") or "")
    args = call.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    if not isinstance(args, dict):
        return None
    base = common(p)
    if name in SHELL or "CommandLine" in args:
        if args.get("Cwd"):
            base["cwd"] = str(args["Cwd"])          # the checkout a git command acts on
        return {**base, "tool_name": "Bash", "tool_input": {"command": str(args.get("CommandLine") or "")},
                "tool_use_id": str(call.get("id") or "")}
    if READING.search(name) or not (WRITING.search(name) or "TargetFile" in args):
        return None
    where = lambda f: f if os.path.isabs(f) else os.path.join(base["cwd"], f)  # noqa: E731
    files = [str(args[k]) for k in PATH_KEYS if isinstance(args.get(k), str) and args[k]][:1]
    patch = next((args[k] for k in ("Patch", "Input", "patch", "input") if isinstance(args.get(k), str)), "")
    if patch:
        files += [f for f in PATCH_FILE.findall(patch) if f not in files]
    if not files:
        return None
    tool_input = {"file_path": where(files[0])}
    if len(files) > 1:
        tool_input["patch_files"] = [where(f) for f in files]
    return {**base, "tool_name": "Write" if name in WRITE or name.startswith(("write", "create")) else "Edit",
            "tool_input": tool_input, "tool_use_id": str(call.get("id") or "")}


def run(event: str, payload: dict) -> tuple:
    sys.path.insert(0, ROOT)
    import hook  # noqa: E402  imported here: most PreInvocation and PreToolUse calls never need it
    os.environ.update(MEMEX_CLIENT="antigravity", CLAUDE_PROJECT_DIR=payload.get("cwd") or "")
    return hook.dispatch(event, {**payload, "hook_event_name": event})


def handle(event: str, p: dict) -> dict:
    sess = str(p.get("conversationId") or "")
    if event == "SessionStart":
        _, out, _ = run("SessionStart", {**common(p), "source": "startup"})
        return inject(context_of(out), take(sess))
    if event == "PreInvocation":
        prompt = str(p.get("lastUserInput") or "")
        if p.get("invocationNum", 0) == 0 and prompt.strip():
            code, out, err = run("UserPromptSubmit", {**common(p), "prompt": prompt})
            if code == 2:                           # a prompt memory or loom refuses: show it, do not run the turn
                return {"injectSteps": [{"errorMessage": {"userMessage": err.strip() or "Stopped by a hook."}}],
                        "terminationBehavior": "terminate"}
            return inject(take(sess), context_of(out))
        return inject(take(sess))
    if event == "PreToolUse":
        payload = tool_call(p)
        if payload is None:
            return {}
        code, out, err = run("PreToolUse", payload)
        if code == 2:
            return {"decision": "deny", "reason": err.strip() or "Held before this action: read the memory first."}
        doc = {}
        if out.strip().startswith("{"):
            try:
                doc = json.loads(out)
            except ValueError:
                doc = {}
        hso = doc.get("hookSpecificOutput") or {}
        decision = hso.get("permissionDecision")
        keep(sess, context_of(out))
        if decision in ("deny", "ask"):
            return {"decision": decision, "reason": str(hso.get("permissionDecisionReason") or "")}
        return {}
    return {}


def shape(event: str, p: dict, answer: dict, ms: int) -> None:
    """Keys and names only, never values: what Antigravity sent and what went back."""
    call = p.get("toolCall") or {}
    args = call.get("args")
    row = {"t": round(time.time()), "event": event, "keys": sorted(p), "ms": ms,
           "tool": call.get("name"), "arg_keys": sorted(args) if isinstance(args, dict) else type(args).__name__,
           "invocation": p.get("invocationNum"), "answer": sorted(answer),
           "child": bool(p.get("rootConversationId")) and p.get("rootConversationId") != p.get("conversationId"),
           "decision": answer.get("decision"), "env": sorted(k for k in os.environ if k.startswith("ANTIGRAVITY_")),
           "subagent": bool(os.environ.get("ANTIGRAVITY_ROOT_CONVERSATION_ID")) and
           os.environ.get("ANTIGRAVITY_ROOT_CONVERSATION_ID") != os.environ.get("ANTIGRAVITY_CONVERSATION_ID")}
    path = os.path.join(STATE, "payloads.jsonl")
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    if os.path.getsize(path) > SHAPES_KEEP * 600:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()[-SHAPES_KEEP:]
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    start = time.time()
    answer: dict = {}
    p: dict = {}
    try:
        p = json.loads(sys.stdin.read() or "{}")
        if isinstance(p, dict):
            answer = handle(event, p) or {}
    except Exception:  # noqa: BLE001  a broken hook must never stop the agent: answer nothing
        answer = {}
    sys.stdout.write(json.dumps(answer))
    try:
        shape(event, p if isinstance(p, dict) else {}, answer, int((time.time() - start) * 1000))
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from loom import env  # noqa: E402
    env.utf8_stdio()
    raise SystemExit(main())
