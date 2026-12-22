#!/usr/bin/env python3
"""Connect OpenAI Codex (CLI, desktop app, IDE extension: all read ~/.codex or $CODEX_HOME) to the memory server.

    python3 adapters/install_codex.py            # install or refresh (safe to rerun)
    python3 adapters/install_codex.py --check    # say what is installed, change nothing
    python3 adapters/install_codex.py --remove   # take out only what this put in

Writes (docs/codex.md has the why):
    hooks.json      SessionStart, UserPromptSubmit, PreToolUse (Bash, apply_patch) and SessionEnd through
                    adapters/codex.py; other hooks in the file are kept
    config.toml     a marked [mcp_servers.lessons] block: mcp_server.py, loom's MCP server
    AGENTS.md       a marked memex section (AGENTS.override.md instead when that one is in use)

Codex runs a new or changed hook only after it is trusted: open the Codex app (Settings > Hooks) or `/hooks` in the
CLI once and trust the memex hooks.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import install_copilot as ic  # noqa: E402  shared helpers: JSON with comments, backups, marked sections

ROOT, PY = ic.ROOT, ic.PY
# the markers keep the names memex used before loom, so a reinstall finds and replaces those blocks
START, END = "<!-- memex:start (tools/install_codex.py) -->", "<!-- memex:end -->"
TOML_START, TOML_END = "# memex:start (tools/install_codex.py)", "# memex:end"
EVENTS = [("SessionStart", None, "session_start.py", 25), ("UserPromptSubmit", None, "user_prompt.py", 30),
          ("PreToolUse", "^(Bash|apply_patch|Edit|Write)$", "path_guard.py", 10), ("SessionEnd", None, "session_end.py", 3)]   # Codex caps SessionEnd at 3 s
MARK = re.compile(r"(hooks|adapters)/codex\.py")   # memex's own wrapper before loom, or this one


def codex_home() -> str:
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def command(script: str, windows: bool = False) -> str:
    path = os.path.join(ROOT, "adapters", "codex.py")
    return f'{"python" if windows else PY} "{path}" {script}'


def our_entries() -> dict:
    out = {}
    for event, matcher, script, timeout in EVENTS:
        entry = {"hooks": [{"type": "command", "command": command(script), "commandWindows": command(script, True),
                            "timeout": timeout, "statusMessage": "memex"}]}
        if matcher:
            entry = {"matcher": matcher, **entry}
        out[event] = entry
    return out


def ours(entry: dict) -> bool:
    return bool(MARK.search(json.dumps(entry).replace("\\\\", "/")))


def set_hooks(path: str, remove: bool, backed_up: list) -> str:
    doc = ic.read_json(path)
    hooks = doc.setdefault("hooks", {})
    before = json.dumps(doc, sort_keys=True)
    for event in list(hooks):
        hooks[event] = [e for e in hooks[event] if not ours(e)]
        if not hooks[event]:
            del hooks[event]
    if not remove:
        for event, entry in our_entries().items():
            hooks.setdefault(event, []).append(entry)
    if json.dumps(doc, sort_keys=True) == before:
        return "current" if not remove else "nothing"
    if remove and doc == {"hooks": {}}:
        os.remove(path)
        return "removed"
    ic.write_json(path, doc, backed_up)
    return "removed" if remove else "written"


def toml_block() -> str:
    bridge = os.path.join(ROOT, "mcp_server.py")
    return (f'{TOML_START}\n[mcp_servers.lessons]\ncommand = {json.dumps(PY)}\nargs = [{json.dumps(bridge)}]\n'
            f'startup_timeout_sec = 20\ntool_timeout_sec = 120\n{TOML_END}\n')


def set_toml(path: str, remove: bool) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    if TOML_START in text and TOML_END in text:
        head, rest = text.split(TOML_START, 1)
        tail = rest.split(TOML_END, 1)[1].lstrip("\n")
        text = head.rstrip("\n") + ("\n\n" + tail if tail.strip() else "\n" if head.strip() else "")
    elif not remove and "[mcp_servers.lessons]" in text:
        return "left alone: config.toml already has another [mcp_servers.lessons]"
    new = text if remove else text.rstrip("\n") + ("\n\n" if text.strip() else "") + toml_block()
    if not os.path.exists(path) and not new.strip():
        return "nothing"
    old = open(path, encoding="utf-8").read() if os.path.exists(path) else None
    if new == old:
        return "current"
    mode = os.stat(path).st_mode & 0o777 if old is not None else 0o600   # config.toml can hold other servers' keys
    if old is not None:
        ic.shutil.copy2(path, f"{path}.bak-memex-{ic.time.strftime('%Y%m%d%H%M%S')}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path + ".tmp-memex", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(new)
    os.chmod(path + ".tmp-memex", mode)
    os.replace(path + ".tmp-memex", path)
    return "removed" if remove else "written"


def agents_file(home: str) -> str:
    override = os.path.join(home, "AGENTS.override.md")
    try:
        if open(override, encoding="utf-8").read().strip() and START not in open(override, encoding="utf-8").read():
            return override                 # Codex reads only the override while it is non-empty
    except OSError:
        pass
    return os.path.join(home, "AGENTS.md")


def status(home: str) -> list[str]:
    hooks = ic.read_json(os.path.join(home, "hooks.json")).get("hooks") or {}
    have = sorted(ev for ev, lst in hooks.items() if any(ours(e) for e in lst))
    toml = ic._read(os.path.join(home, "config.toml"))
    return [f"Codex home {home}",
            f"  hooks          {', '.join(have) or 'none'}",
            f"  MCP server     {'yes' if TOML_START in toml else 'no'}",
            f"  instructions   {'yes' if START in ic._read(agents_file(home)) else 'no'}: {agents_file(home)}"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--remove", action="store_true")
    a = ap.parse_args()
    home, backed_up = codex_home(), []
    if a.check:
        print("\n".join(status(home)))
        return 0
    print("hooks:", set_hooks(os.path.join(home, "hooks.json"), a.remove, backed_up))
    print("MCP server:", set_toml(os.path.join(home, "config.toml"), a.remove))
    print("instructions:", ic.set_section(agents_file(home), a.remove, START, END, ic.INSTRUCTIONS))
    if not a.remove:
        print("Trust the memex hooks once: Codex app > Settings > Hooks, or /hooks in the CLI. Then restart Codex.")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from loom import env  # noqa: E402
    env.utf8_stdio()
    raise SystemExit(main())
