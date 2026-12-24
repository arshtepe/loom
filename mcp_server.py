#!/usr/bin/env python3
"""The one MCP server a session talks to (stdio; each session starts its own): loom's tools, served here
from the local state files, plus every memory tool, forwarded to the memex server.

Registered under the name `lessons` (install.py), the name the memory server had, so tool names stay
`mcp__lessons__<tool>`: permission allowlists, memories and habits that name them keep working.

Forwarding goes through memex's tools/mcp_bridge.py (token and memory-domain header from hooks/server_auth.py, server-
sent events). The memory tool list is cached in state/memex-tools.json, so a session that starts while memex is down
still sees every tool, and a call made then gets a clear error instead of a missing tool. Each line on stdin is one
JSON-RPC message; each answer is one line on stdout. Python 3.9+, standard library only.

With --shared it is something else: the one queue server of this computer, which owns the shared resources and the line
of jobs for them (loom/queue_server.py). loom/queue_client.py starts it when somebody needs it; nobody does by hand.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__" and sys.argv[1:] == ["--shared"]:
    from loom import queue_server
    sys.exit(queue_server.main())
from loom import coordination as co  # noqa: E402
from loom import env  # noqa: E402

HAVE_MEMEX = env.use_memex()
if HAVE_MEMEX:
    sys.path.append(os.path.join(env.MEMEX, "tools"))
    import mcp_bridge  # noqa: E402  (memex: forwards to its HTTP MCP endpoint with the token)

TOOLS_CACHE = env.state_file("memex-tools.json")
S, I, B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
SESSION = {"type": "string", "description": "your session id, printed at session start (8+ characters)"}


def tool(name: str, fn, desc: str, props: dict, required: list) -> dict:
    return {"name": name, "fn": fn, "description": desc,
            "inputSchema": {"type": "object", "properties": props, "required": required}}


OWN = {t["name"]: t for t in [
    tool("path_lock", co.path_lock,
         "Tell other Claude sessions what part of a checkout you are working on, e.g. path=<checkout>/services/llm, "
         "purpose=\"TICKET-12 classifier\". SHARED by default: others can still edit there (sessions cooperate: one on "
         "the frontend and one on the backend is fine), but it counts as activity, so nobody switches that checkout's "
         "branch under you. exclusive=true also stops others editing inside the path; use it rarely. Paths are per "
         "folder, never per project. force: only with the user's explicit say-so.",
         {"session": SESSION, "path": S, "purpose": S, "exclusive": B, "ttl_minutes": I, "force": B},
         ["session", "path", "purpose"]),
    tool("path_unlock", co.path_unlock, "Drop your claims under `path`, or all of them. Do it when you finish working somewhere.",
         {"session": SESSION, "path": S}, ["session"]),
    tool("path_locks", co.path_locks, "All live claims, and which sessions are working in which checkout right now.", {}, []),
    tool("checkout_status", co.checkout_status,
         "Before a branch switch, rebase, pull or stash: who else is working in this checkout, on what, and whether "
         "switching now would be allowed.", {"path": S, "session": S}, ["path"]),
    tool("status_set", co.status_set,
         "Say in one short line what this session is doing now, e.g. \"rebasing TICKET-12 on main before the dev "
         "deploy\". Other sessions see it at start and in coordination messages.", {"session": SESSION, "text": S},
         ["session", "text"]),
    tool("sessions_active", co.sessions_active, "Which Claude sessions are active right now, where, and on what.", {}, []),
    tool("resource_acquire", co.resource_acquire,
         "Take a shared machine resource before a job that saturates it: `gpu` (video generation, local model "
         "inference), `lan-llm` (batch jobs on the LAN model box), or any name (undeclared names are exclusive). "
         "Capacity comes from config/resources.json; `units` is how much of it this job takes. Never blocks: it returns "
         "GRANTED, or WAIT with who holds it, what for, and your place in the queue. On WAIT do not run the job anyway: "
         "tell the user who holds it, then ask again later (asking again keeps your place; a place lapses after 15 min "
         "without asking). A hold expires after ttl_minutes unless renewed by calling this again, so renew during long "
         "jobs. resource_release when the job ends; session end releases everything.",
         {"session": SESSION, "resource": S, "purpose": S, "units": I, "ttl_minutes": I}, ["session", "resource", "purpose"]),
    tool("resource_release", co.resource_release,
         "Give back a resource (or, with no name, every resource and queue place this session has).",
         {"session": SESSION, "resource": S}, ["session"]),
    tool("resources_status", co.resources_status, "Who holds each shared resource (gpu, lan-llm, ...), for what, and who is waiting.",
         {"resource": S}, []),
]}


def listed(t: dict) -> dict:
    return {k: t[k] for k in ("name", "description", "inputSchema")}


def ok(msg: dict, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": msg.get("id"), "result": result}


def err(msg: dict, text: str, code: int = -32000) -> dict:
    return {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": code, "message": text}}


def forward(msg: dict) -> list:
    if not HAVE_MEMEX:
        return [err(msg, f"no memex checkout at {env.MEMEX}: memory tools are unavailable")]
    return mcp_bridge.forward(msg)


def memex_tools(msg: dict) -> list:
    answers = forward({**msg, "method": "tools/list"})
    tools = next((a["result"].get("tools") for a in answers if isinstance(a.get("result"), dict)), None)
    if tools is not None:
        try:
            with open(TOOLS_CACHE, "w", encoding="utf-8") as fh:
                json.dump(tools, fh)
        except OSError:
            pass
        return tools
    try:
        with open(TOOLS_CACHE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def handle(msg: dict) -> list:
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        up = [a for a in forward(msg) if isinstance(a.get("result"), dict)]
        result = up[0]["result"] if up else {"protocolVersion": (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"}
        result["capabilities"] = {**(result.get("capabilities") or {}), "tools": {"listChanged": False}}
        result["serverInfo"] = {"name": "loom", "version": "1"}
        return [ok(msg, result)]
    if mid is None:                                   # a notification: memex may care, nothing goes back
        forward(msg)
        return []
    if method == "ping":
        return [ok(msg, {})]
    if method == "tools/list":
        own = [listed(t) for t in OWN.values()]
        return [ok(msg, {"tools": own + [t for t in memex_tools(msg) if t.get("name") not in OWN]})]
    if method == "tools/call":
        p = msg.get("params") or {}
        t = OWN.get(p.get("name"))
        if t:
            args = {k: v for k, v in (p.get("arguments") or {}).items() if k in t["inputSchema"]["properties"]}
            try:
                text, is_err = str(t["fn"](**args)), False
            except Exception as e:  # noqa: BLE001
                text, is_err = f"ERROR: {type(e).__name__}: {e}", True
            return [ok(msg, {"content": [{"type": "text", "text": text}], "isError": is_err})]
    return forward(msg)


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        for a in handle(msg):
            sys.stdout.write(json.dumps(a) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    env.utf8_stdio()
    raise SystemExit(main())
