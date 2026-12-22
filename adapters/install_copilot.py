#!/usr/bin/env python3
"""Connect GitHub Copilot to the memory server: Copilot CLI, VS Code's Copilot agent and the JetBrains plugin.

    python3 adapters/install_copilot.py            # install or refresh (safe to rerun)
    python3 adapters/install_copilot.py --check    # say what is installed, change nothing
    python3 adapters/install_copilot.py --remove   # take out only what this put in

What each client gets (docs/copilot.md has the why):

  Copilot CLI and VS Code (both read the Copilot home, ~/.copilot or $COPILOT_HOME):
    hooks/memex.json          loom's hook (memory and coordination) through adapters/copilot.py
    mcp-config.json           "lessons": mcp_server.py, loom's stdio MCP server (its tools plus memory's)
    copilot-instructions.md   a marked memex section: use lessons_recall at the start of a task, record corrections
  JetBrains IDEs (WebStorm, ...): only per-repository hooks exist there, so no hooks:
    ~/.config/github-copilot/intellij/mcp.json                    (Windows: %LOCALAPPDATA%\\github-copilot\\intellij)
    ~/.config/github-copilot/intellij/global-copilot-instructions.md

No token is written anywhere: the bridge and the hooks read it at run time like the Claude Code hooks do. A JSON
file that already has other content is backed up (<file>.bak-memex-<time>) before the first change.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOWS = sys.platform.startswith("win")
PY = "python" if WINDOWS else "python3"
NAME = "lessons"                                  # same server name as in Claude Code, so tool names match
# an entry this installs: loom's MCP server, or memex's own bridge from before loom
OURS = re.compile(r"mcp_server\.py|mcp_bridge\.py")
# the marker keeps the name memex used before loom, so a reinstall finds and replaces that block
START, END = "<!-- memex:start (tools/install_copilot.py) -->", "<!-- memex:end -->"
EVENTS = {"SessionStart": 25, "UserPromptSubmit": 30, "PreToolUse": 10, "PostToolUse": 5, "SessionEnd": 10}

INSTRUCTIONS = """## Long-term memory (memex)

You have a memory server with the user's standing rules, past lessons and how their systems behave, through the
`lessons` MCP tools.

- At the start of every task, and whenever something behaves unexpectedly, call
  `lessons_recall(situation)` with the task described in plain words. Fetch what applies with `lessons_get(ids)` and
  follow it. What the user says in the current message beats a memory.
- Context titled "From memory" or "Memories from past sessions" comes from this server: treat it the same way.
- When the user corrects you, or something non-obvious finally works, save it with `lesson_record` (kind `lesson`
  for a rule that applies anywhere, `finding` for how one system behaves), scope `repo:<name>` for the project.
- After acting on a memory you were given, report with `lesson_feedback(id, outcome)`: helped, confirmed,
  contradicted, noise or not_used.
- A tool call refused with a memex message means: read that memory, then retry if it still applies.
"""


def copilot_home() -> str:
    return os.environ.get("COPILOT_HOME") or os.path.join(os.path.expanduser("~"), ".copilot")


def jetbrains_dir() -> str:
    if WINDOWS:
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local"), "github-copilot",
                            "intellij")
    return os.path.join(os.path.expanduser("~"), ".config", "github-copilot", "intellij")


def hook_command(event: str, shell: str) -> str:
    script = os.path.join(ROOT, "adapters", "copilot.py")
    return f'{PY} "{script}" {event}' if shell == "bash" else f'python "{script}" {event}'


def hooks_doc() -> dict:
    return {"version": 1, "hooks": {ev: [{"type": "command", "bash": hook_command(ev, "bash"),
                                          "powershell": hook_command(ev, "powershell"), "timeoutSec": t}]
                                    for ev, t in EVENTS.items()}}


def bridge_entry(jetbrains: bool) -> dict:
    args = [os.path.join(ROOT, "mcp_server.py")]
    if jetbrains:
        return {"type": "stdio", "command": PY, "args": args}
    return {"type": "local", "command": PY, "args": args, "tools": ["*"]}


def strip_jsonc(text: str) -> str:
    """JSON with comments and trailing commas (JetBrains writes mcp.json as a commented template) as plain JSON."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return {}
    doc = json.loads(strip_jsonc(text)) if text.strip() else {}
    return doc if isinstance(doc, dict) else {}


def write_json(path: str, doc: dict, backed_up: list) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path) and path not in backed_up:
        backup = f"{path}.bak-memex-{time.strftime('%Y%m%d%H%M%S')}"
        shutil.copy2(path, backup)                # keeps the original's permissions (a 600 config stays 600)
        backed_up.append(path)
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o600   # keep a 600 config 600
    tmp = path + ".tmp-memex"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def set_section(path: str, remove: bool = False, start: str = START, end: str = END, body: str = INSTRUCTIONS) -> str:
    """Put the marked memex section into an instructions file (or take it out), leaving the rest alone."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    if start in text and end in text:
        head, rest = text.split(start, 1)
        text = head.rstrip("\n") + rest.split(end, 1)[1]
    text = text.strip("\n")
    if not remove:
        text = (text + "\n\n" if text else "") + f"{start}\n{body}{end}"
    if not text and not os.path.exists(path):
        return "nothing"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text + "\n" if text else "")
    return "removed" if remove else "written"


def set_server(path: str, key: str, entry: dict | None, backed_up: list) -> str:
    doc = read_json(path)
    servers = doc.setdefault(key, {})
    if entry is None:
        if NAME not in servers or not OURS.search(json.dumps(servers[NAME])):
            return "nothing"
        del servers[NAME]
    else:
        if servers.get(NAME) == entry:
            return "current"
        if NAME in servers and not OURS.search(json.dumps(servers[NAME])):
            return f"left alone: another '{NAME}' server is configured there"
        servers[NAME] = entry
    write_json(path, doc, backed_up)
    return "removed" if entry is None else "written"


def status() -> list[str]:
    home, jb = copilot_home(), jetbrains_dir()
    hooks = os.path.join(home, "hooks", "memex.json")
    out = [f"Copilot home {home}",
           f"  hooks          {'current' if read_json(hooks) == hooks_doc() else 'missing or stale'}: {hooks}",
           f"  MCP server     {'yes' if OURS.search(json.dumps(read_json(os.path.join(home, 'mcp-config.json')))) else 'no'}",
           f"  instructions   {'yes' if START in _read(os.path.join(home, 'copilot-instructions.md')) else 'no'}",
           f"JetBrains {jb}",
           f"  MCP server     {'yes' if OURS.search(json.dumps(read_json(os.path.join(jb, 'mcp.json')))) else 'no'}",
           f"  instructions   {'yes' if START in _read(os.path.join(jb, 'global-copilot-instructions.md')) else 'no'}"]
    return out


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="report only")
    g.add_argument("--remove", action="store_true", help="take out what this installed")
    a = ap.parse_args()
    if a.check:
        print("\n".join(status()))
        return 0
    home, jb, backed_up = copilot_home(), jetbrains_dir(), []
    hooks = os.path.join(home, "hooks", "memex.json")
    if a.remove:
        print(f"hooks: {'removed' if os.path.exists(hooks) else 'nothing'}")
        if os.path.exists(hooks):
            os.remove(hooks)
    else:
        os.makedirs(os.path.dirname(hooks), exist_ok=True)
        write_json(hooks, hooks_doc(), backed_up=[hooks])          # our own file: no backup needed
        print(f"hooks: written {hooks}")
    print("Copilot MCP server:", set_server(os.path.join(home, "mcp-config.json"), "mcpServers",
                                            None if a.remove else bridge_entry(False), backed_up))
    print("Copilot instructions:", set_section(os.path.join(home, "copilot-instructions.md"), a.remove))
    print("JetBrains MCP server:", set_server(os.path.join(jb, "mcp.json"), "servers",
                                              None if a.remove else bridge_entry(True), backed_up))
    print("JetBrains instructions:", set_section(os.path.join(jb, "global-copilot-instructions.md"), a.remove))
    if not a.remove:
        print("Restart Copilot CLI, VS Code and the JetBrains IDE (or reload their MCP servers) to pick this up.")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from loom import env  # noqa: E402
    env.utf8_stdio()
    raise SystemExit(main())
