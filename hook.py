#!/usr/bin/env python3
"""The one hook every Claude Code event runs: `python3 hook.py <Event>`, the event's JSON payload on stdin.

It runs loom's own checks and the memory hooks memex declares for the event (memex hooks/manifest.json),
and gives Claude Code one answer:

  SessionStart       memory's start block, then the session board (who else works where, resources, jobs)
  UserPromptSubmit   memory for the prompt; the session's line on the board; a job's completion notice ends it
  PreToolUse         stop first on a held resource or another session's checkout (loom), then memory at the
                     action (memex path_guard.py, phase_recall.py); a background Bash call goes on the jobs board
  SessionEnd         memory's handoff; the session's claims, resource holds and jobs released
  other events       memory's hooks only

Memory hooks run as subprocesses with the payload, in parallel, each with the time memex gives it. Their answers are
merged: exit 2 from any stops the call with every blocking message; JSON answers are combined (a Stop "block" wins and
reasons are joined; additionalContext is joined); plain text is joined. Anything that fails in loom's own
part allows the call: a hook that can wedge a session is worse than none. Exit codes are only 0 and 2.

Python 3.9+, standard library only (macOS system python runs this).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from loom import env  # noqa: E402

MEMEX_MANIFEST = os.path.join(env.MEMEX_HOOKS, "manifest.json")
PY = sys.executable or "python3"


def memex_hooks(event: str, tool: str = "") -> list:
    try:
        with open(MEMEX_MANIFEST, encoding="utf-8") as fh:
            entries = json.load(fh).get(event) or []
    except (OSError, ValueError):
        return []
    return [e for e in entries if not e.get("matcher") or (tool and re.fullmatch(e["matcher"], tool))]


def run_memex(entries: list, payload: dict) -> list:
    """[(code, stdout, stderr)] of each memory hook, run side by side."""
    data = json.dumps(payload)
    utf8 = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}   # they print UTF-8 on Windows too
    out: list = [None] * len(entries)

    def one(i: int, e: dict) -> None:
        cmd = [PY, os.path.join(env.MEMEX_HOOKS, e["script"]), *e.get("args", [])]
        try:
            p = subprocess.run(cmd, input=data, capture_output=True, encoding="utf-8", errors="replace", env=utf8,
                               timeout=float(e.get("timeout", 10)))
            out[i] = (p.returncode, p.stdout, p.stderr)
        except Exception as ex:  # noqa: BLE001  a memory hook that fails or hangs never stops the session
            out[i] = (0, "", f"{e['script']}: {type(ex).__name__}")
    threads = [threading.Thread(target=one, args=(i, e)) for i, e in enumerate(entries)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


def merge(event: str, results: list) -> tuple:
    """One (code, stdout, stderr) from many hook answers."""
    blocks = [err.strip() for code, _, err in results if code == 2 and err.strip()]
    if any(code == 2 for code, _, _ in results):
        return 2, "", "\n\n".join(blocks) or "Blocked by a hook."
    texts, ctx, doc = [], [], {}
    for _, out, _ in results:
        s = (out or "").strip()
        if not s:
            continue
        try:
            d = json.loads(s)
        except ValueError:
            d = None
        if not isinstance(d, dict):
            texts.append(s)
            continue
        hso = d.pop("hookSpecificOutput", None) or {}
        if hso.get("additionalContext"):
            ctx.append(hso["additionalContext"])
        for k, v in hso.items():
            if k not in ("additionalContext", "hookEventName"):
                doc.setdefault("hookSpecificOutput", {}).setdefault(k, v)
        if d.get("decision") == "block":
            doc["decision"] = "block"
            doc["reason"] = "\n\n".join(x for x in (doc.get("reason"), d.get("reason")) if x)
        for k, v in d.items():
            if k not in ("decision", "reason"):
                doc.setdefault(k, v)
    if not doc and not ctx:
        return 0, "\n\n".join(texts), ""
    if texts:                           # plain-text context next to JSON answers: carry it as context too
        ctx = texts + ctx
    if ctx:
        doc.setdefault("hookSpecificOutput", {}).update({"hookEventName": event, "additionalContext": "\n\n".join(ctx)})
    return 0, json.dumps(doc), ""


def own_before(event: str, payload: dict) -> tuple:
    """Loom's checks that may stop a tool call, before memory runs: (message or "", context or "")."""
    if event != "PreToolUse":
        return "", ""
    from loom import guards
    tool, inp = payload.get("tool_name") or "", payload.get("tool_input") or {}
    sess, cwd = payload.get("session_id") or "", payload.get("cwd") or os.getcwd()
    if tool == "Bash":
        wait = guards.resource_wait(sess, inp.get("command") or "")
        if wait:
            return wait, ""
    stop = guards.lock_check(sess, tool, inp, cwd)
    if stop:
        return stop, ""
    note = guards.job_started(sess, payload.get("tool_use_id") or "", inp, cwd) if tool == "Bash" else ""
    return "", note


def own_after(event: str, payload: dict) -> str:
    """Loom's part of the answer once memory has run: text to add, or ""."""
    from loom import coordination, guards, presence
    sess, cwd = (payload.get("session_id") or "")[:12], payload.get("cwd") or os.getcwd()
    if event == "SessionStart":
        board = coordination.board(sess)
        return f"## Other sessions on this machine\n\n{board}" if board else ""
    if event == "UserPromptSubmit":
        text = payload.get("prompt") or ""
        if text.lstrip().startswith("<task-notification"):
            guards.job_ended(text)
        elif sess and text.strip():
            root, _, branch = guards.repo_of(cwd)
            presence.update(sess, ask=text, root=root or None, branch=branch or None, cwd=cwd, account=account(cwd))
        return ""
    if event == "SessionEnd":
        coordination.session_end(sess)
    return ""


def account(cwd: str) -> str | None:
    try:
        env.use_memex()
        import account as acct
        return acct.whoami(cwd)
    except Exception:  # noqa: BLE001
        return None


def skip_phase_recall(entries: list) -> list:
    """Phase lookups run on the LAN model box; while a batch job holds it (resource `lan-llm`), they would be slow and
    change what it picks, and a session waits on none of them. Skip them then."""
    if not any(e["script"] == "phase_recall.py" for e in entries):
        return entries
    try:
        from loom import resources
        busy = any(r["holders"] for r in resources.status("lan-llm"))
    except Exception:  # noqa: BLE001
        busy = False
    return [e for e in entries if e["script"] != "phase_recall.py"] if busy else entries


def dispatch(event: str, payload: dict) -> tuple:
    """(exit code, stdout, stderr) for one event. Also what the Codex and Copilot adapters call."""
    try:
        stop, note = own_before(event, payload)
    except Exception:  # noqa: BLE001
        stop, note = "", ""
    if stop:
        return 2, "", stop
    entries = skip_phase_recall(memex_hooks(event, payload.get("tool_name") or ""))
    results = run_memex(entries, payload)
    try:
        extra = own_after(event, payload)
    except Exception:  # noqa: BLE001
        extra = ""
    if note:
        results.append((0, json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": note}}), ""))
    if extra:
        results.append((0, extra, ""))
    return merge(event, results)


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if not isinstance(payload, dict) or not event:
        return 0
    payload.setdefault("hook_event_name", event)
    code, out, err = dispatch(event, payload)
    if out:
        sys.stdout.write(out if out.endswith("\n") else out + "\n")
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")
    return 2 if code == 2 else 0


if __name__ == "__main__":
    env.utf8_stdio()
    raise SystemExit(main())
