#!/usr/bin/env python3
"""Connect Google Antigravity (the app, its IDE and CLI: all read ~/.gemini/config) to loom and the memory server.

    python3 adapters/install_antigravity.py            # install or refresh (safe to rerun)
    python3 adapters/install_antigravity.py --check    # say what is installed, change nothing
    python3 adapters/install_antigravity.py --remove   # take out only what this put in

Everything goes into one plugin folder of its own, ~/.gemini/config/plugins/loom/ (docs/antigravity.md has the why):
    plugin.json        the marker that makes the folder a plugin
    hooks.json         SessionStart, PreInvocation and PreToolUse through adapters/antigravity.py
    mcp_config.json    the `lessons` MCP server: mcp_server.py, loom's MCP server (no token in the file)
    rules/AGENTS.md    how to use the memory tools

No file of the user's is edited. The plugin can be switched off in Antigravity's settings like any other; a new
conversation picks it up.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import install_copilot as ic  # noqa: E402  shared: the instructions text, JSON with comments, python name

ROOT, PY = ic.ROOT, ic.PY
NAME = "loom"
ADAPTER = os.path.join(ROOT, "adapters", "antigravity.py")
# (event, matcher or None, seconds). PreInvocation runs before every model call; only the first of a turn waits on
# memory (the prompt hook allows itself 24 s), the rest hand over what was kept and return at once.
EVENTS = [("SessionStart", None, 25), ("PreInvocation", None, 30), ("PreToolUse", "*", 10)]


def config_dir() -> str:
    return os.environ.get("LOOM_ANTIGRAVITY_DIR") or os.path.join(os.path.expanduser("~"), ".gemini", "config")


def plugin_dir(home: str) -> str:
    return os.path.join(home, "plugins", NAME)


def files() -> dict:
    """{relative path: content} of the plugin."""
    hooks: dict = {}
    for event, matcher, timeout in EVENTS:
        handler = {"type": "command", "command": f'{PY} "{ADAPTER}" {event}', "timeout": timeout}
        hooks[event] = [{"matcher": matcher, "hooks": [handler]}] if matcher else [handler]
    server = {"command": PY, "args": [os.path.join(ROOT, "mcp_server.py")]}
    manifest = {"name": NAME, "description": "loom: long-term memory (memex) and coordination between sessions"}
    return {"plugin.json": json.dumps(manifest, indent=2) + "\n",
            "hooks.json": json.dumps({NAME: hooks}, indent=2) + "\n",
            "mcp_config.json": json.dumps({"mcpServers": {ic.NAME: server}}, indent=2) + "\n",
            os.path.join("rules", "AGENTS.md"): ic.INSTRUCTIONS.rstrip("\n") + "\n"}


def ours(pdir: str) -> bool:
    """The folder holds this installer's plugin (and not someone else's plugin called loom)."""
    return "adapters/antigravity.py" in ic._read(os.path.join(pdir, "hooks.json")).replace("\\\\", "/").replace("\\", "/")


def read_json(path: str) -> dict:
    """A JSON file as a dict; {} when it is missing, empty or broken (Antigravity's own files are not ours to fix)."""
    try:
        return ic.read_json(path)
    except (OSError, ValueError):
        return {}


def other_lessons_server(home: str) -> bool:
    """The global mcp_config.json already has a `lessons` server that is not loom's: then the plugin brings none."""
    entry = (read_json(os.path.join(home, "mcp_config.json")).get("mcpServers") or {}).get(ic.NAME)
    return bool(entry) and not ic.OURS.search(json.dumps(entry))


def write(path: str, text: str) -> bool:
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp-loom", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(path + ".tmp-loom", path)
    return True


def install(home: str) -> list[str]:
    pdir = plugin_dir(home)
    if os.path.exists(os.path.join(pdir, "plugin.json")) and not ours(pdir):
        return [f"left alone: {pdir} is another plugin called {NAME}"]
    want = files()
    lines = []
    if other_lessons_server(home):
        want.pop("mcp_config.json")
        lines.append(f"MCP server: left alone, {os.path.join(home, 'mcp_config.json')} already has a `{ic.NAME}` server")
        try:
            os.remove(os.path.join(pdir, "mcp_config.json"))
        except OSError:
            pass
    changed = [rel for rel, text in want.items() if write(os.path.join(pdir, rel), text)]
    lines.insert(0, f"plugin {pdir}: " + (f"written ({', '.join(changed)})" if changed else "current"))
    if disabled(home):
        lines.append(f"note: the {NAME} plugin is switched off in Antigravity's settings (config.json); turn it on there")
    return lines


def remove(home: str) -> list[str]:
    pdir = plugin_dir(home)
    if not os.path.isdir(pdir):
        return ["nothing to remove"]
    if not ours(pdir):
        return [f"left alone: {pdir} is not loom's plugin"]
    for rel in files():
        try:
            os.remove(os.path.join(pdir, rel))
        except OSError:
            pass
    for d in (os.path.join(pdir, "rules"), pdir):
        try:
            os.rmdir(d)
        except OSError:
            pass
    return [f"removed {pdir}" + (" (other files in it were kept)" if os.path.isdir(pdir) else "")]


def disabled(home: str) -> bool:
    entry = (read_json(os.path.join(home, "config.json")).get("plugins") or {}).get(NAME) or {}
    return entry.get("enabled") is False


def status(home: str) -> list[str]:
    pdir = plugin_dir(home)
    have = read_json(os.path.join(pdir, "hooks.json")).get(NAME) or {}
    mcp = (read_json(os.path.join(pdir, "mcp_config.json")).get("mcpServers") or {}).get(ic.NAME)
    return [f"Antigravity config {home}",
            f"  plugin         {'yes' if ours(pdir) else 'no'}: {pdir}" + (" (switched off in settings)" if disabled(home) else ""),
            f"  hooks          {', '.join(sorted(have)) or 'none'}",
            f"  MCP server     {'yes' if mcp else 'no' + (' (another lessons server is configured)' if other_lessons_server(home) else '')}",
            f"  instructions   {'yes' if os.path.exists(os.path.join(pdir, 'rules', 'AGENTS.md')) else 'no'}"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--remove", action="store_true")
    a = ap.parse_args()
    home = config_dir()
    if a.check:
        print("\n".join(status(home)))
        return 0
    print("\n".join(remove(home) if a.remove else install(home)))
    if not a.remove:
        print("Start a new Antigravity conversation to load it (Additional options > MCP Servers lists `lessons`).")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from loom import env  # noqa: E402
    env.utf8_stdio()
    raise SystemExit(main())
