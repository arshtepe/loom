#!/usr/bin/env python3
"""Make loom the entry point of Claude Code: its hook for every event and its MCP server, in place of
memex's own. Safe to rerun; --check only reports; --remove puts memex's own hooks and MCP entry back.

    python3 install.py                         # every Claude config dir that has memex wired (~/.claude, ~/.claude-*)
    python3 install.py --config-dir ~/.claude  # just this one (repeatable)
    python3 install.py --check
    python3 install.py --remove
    python3 install.py --user-name Alice       # how the CLAUDE.md section names the person (default: the user)

Per config dir:
  settings.json  hook entries that run a memex hook script (memex hooks/manifest.json) are replaced by one
                 `hook.py <Event>` entry per event; every other hook (another tool's) is left as it is.
  .claude.json   the `lessons` MCP server becomes `python3 mcp_server.py` (stdio). The name stays `lessons`, so tool
                 names (mcp__lessons__*) in permission lists and memories keep working. Done through `claude mcp`
                 when the CLI is there (it owns that file while sessions run), else edited with a backup.
  CLAUDE.md      loom's section (instructions.md) between markers; an unmarked copy of the same section
                 (heading "## Other sessions, and not stepping on them") is replaced by it.
Every file changed is backed up first as <file>.bak-loom-<time>. Running sessions pick up hook changes at once.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from loom import env  # noqa: E402

START, END = "<!-- loom:start (install.py) -->", "<!-- loom:end -->"
OLD_MARKERS = [("<!-- orchestrator:start (install.py) -->", "<!-- orchestrator:end -->")]   # before loom had its name
HEADING = "## Other sessions, and not stepping on them"
NAME = "lessons"
# event -> (matcher, timeout): the dispatcher runs memex's hooks inside its own, so it needs their longest time and a
# little more; PreToolUse covers every tool any memex hook or loom looks at
EVENTS = {"SessionStart": (None, 30), "UserPromptSubmit": (None, 35), "PreCompact": (None, 25), "SessionEnd": (None, 25),
          "Stop": (None, 15), "PreToolUse": ("Edit|Write|MultiEdit|NotebookEdit|Bash|Agent|Task", 10),
          "PostToolUseFailure": ("Bash", 10)}
STAMP = time.strftime("%Y%m%d%H%M%S")


def memex_scripts() -> set:
    try:
        with open(os.path.join(env.MEMEX_HOOKS, "manifest.json"), encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError):
        return set()
    return {e["script"] for k, arr in m.items() if not k.startswith("_") for e in arr}


def is_memex(cmd: str, scripts: set) -> bool:
    m = re.search(r"\.memex[/\\]memex[/\\]hooks[/\\]([\w.-]+\.py)", cmd or "")
    return bool(m and m.group(1) in scripts)


def is_ours(cmd: str) -> bool:
    """loom's hook, or the same hook from before it had its own folder (~/.memex/orchestrator)."""
    return bool(re.search(r"(\.loom|\.memex[/\\]orchestrator)[/\\]hook\.py", cmd or ""))


def command_prefix(hooks: dict) -> tuple:
    """(python, home expression) as the existing memex entries spell them, e.g. ('python3', '$HOME')."""
    for arr in hooks.values():
        for e in arr:
            for h in e.get("hooks", []):
                m = re.match(r'^\s*(\S+)\s+"?(.*?)[/\\]\.memex[/\\]', h.get("command") or "")
                if m:
                    return m.group(1), m.group(2)
    return "python3", "$HOME"


def backup(path: str) -> None:
    if os.path.exists(path):
        shutil.copy2(path, f"{path}.bak-loom-{STAMP}")


def read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}


def write_json(path: str, doc: dict) -> None:
    """Replace the file, keeping its permissions: ~/.claude.json is 600 and must stay that way."""
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o600
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def set_hooks(cfg: str, remove: bool) -> str:
    path = os.path.join(cfg, "settings.json")
    doc = read_json(path)
    hooks = doc.get("hooks") or {}
    scripts = memex_scripts()
    py, home = command_prefix(hooks)
    out: dict = {}
    for ev, arr in hooks.items():                    # everything that is neither memex's nor ours stays
        keep = []
        for e in arr:
            hs = [h for h in e.get("hooks", []) if not is_memex(h.get("command"), scripts) and not is_ours(h.get("command"))]
            if hs:
                keep.append({**e, "hooks": hs})
        if keep:
            out[ev] = keep
    if remove:                                       # memex's own hooks back, from its manifest
        m = read_json(os.path.join(env.MEMEX_HOOKS, "manifest.json"))
        for ev, arr in m.items():
            if ev.startswith("_"):
                continue
            for e in arr:
                cmd = f'{py} "{home}/.memex/memex/hooks/{e["script"]}"' + "".join(f" {a}" for a in e.get("args", []))
                entry = {"hooks": [{"type": "command", "command": cmd, "timeout": e.get("timeout", 10)}]}
                if e.get("matcher"):
                    entry["matcher"] = e["matcher"]
                out.setdefault(ev, []).insert(0, entry)
    else:
        for ev, (matcher, timeout) in EVENTS.items():
            entry = {"hooks": [{"type": "command", "command": f'{py} "{home}/.loom/hook.py" {ev}',
                                "timeout": timeout}]}
            if matcher:
                entry["matcher"] = matcher
            out.setdefault(ev, []).insert(0, entry)
    if out == hooks:
        return "unchanged"
    backup(path)
    doc["hooks"] = out
    write_json(path, doc)
    return "memex hooks restored" if remove else "loom hook on every event"


def mcp_entry(remove: bool) -> dict:
    if remove:
        return {"type": "http", "url": os.environ.get("LESSONS_SERVER", "http://127.0.0.1:8765").rstrip("/") + "/mcp",
                "headersHelper": f'"/usr/bin/python3" "{os.path.join(env.MEMEX, "tools", "mcp_headers.py")}"'}
    return {"type": "stdio", "command": sys.executable if os.name == "nt" else "/usr/bin/python3",
            "args": [os.path.join(ROOT, "mcp_server.py")]}


def set_mcp(cfg: str, remove: bool) -> str:
    """User-scope MCP server `lessons` in <cfg>/.claude.json (or ~/.claude.json for the default config dir)."""
    path = os.path.join(cfg, ".claude.json")
    if os.path.realpath(cfg) == os.path.realpath(os.path.expanduser("~/.claude")):
        path = os.path.expanduser("~/.claude.json")
    entry = mcp_entry(remove)
    current = (read_json(path).get("mcpServers") or {}).get(NAME)
    if current == entry:
        return "unchanged"
    if current is None and not remove and not os.path.exists(path):
        return "no .claude.json here; skipped"
    backup(path)
    cli = shutil.which("claude")
    if cli:
        e = dict(os.environ)
        e.pop("CLAUDE_CONFIG_DIR", None)
        if path != os.path.expanduser("~/.claude.json"):     # the default dir keeps its state in ~/.claude.json
            e["CLAUDE_CONFIG_DIR"] = cfg
        subprocess.run([cli, "mcp", "remove", NAME, "-s", "user"], env=e, capture_output=True, timeout=60,
                       encoding="utf-8", errors="replace")
        r = subprocess.run([cli, "mcp", "add-json", NAME, json.dumps(entry), "-s", "user"], env=e, capture_output=True,
                           text=True, timeout=60, encoding="utf-8", errors="replace")
        if r.returncode == 0 and (read_json(path).get("mcpServers") or {}).get(NAME) == entry:
            return f"{'memex HTTP' if remove else 'loom stdio'} (claude mcp)"
    doc = read_json(path)
    doc.setdefault("mcpServers", {})[NAME] = entry
    write_json(path, doc)
    return f"{'memex HTTP' if remove else 'loom stdio'} (edited)"


def set_instructions(cfg: str, remove: bool, user: str) -> str:
    path = os.path.join(cfg, "CLAUDE.md")
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    before = text
    for a, b in OLD_MARKERS:                          # the same section under its earlier markers: take it out
        if a in text and b in text:
            head, rest = text.split(a, 1)
            text = head.rstrip("\n") + "\n\n" + rest.split(b, 1)[1].lstrip("\n")
    if START in text and END in text:
        head, rest = text.split(START, 1)
        text = head.rstrip("\n") + "\n\n" + rest.split(END, 1)[1].lstrip("\n")
    elif HEADING in text:                              # the same section written in by hand before loom
        i = text.index(HEADING)
        j = text.find("\n## ", i + len(HEADING))
        text = text[:i].rstrip("\n") + "\n\n" + (text[j + 1:] if j >= 0 else "")
    text = text.strip("\n")
    if not remove:
        with open(os.path.join(ROOT, "instructions.md"), encoding="utf-8") as fh:
            body = fh.read().replace("{user}", user).strip("\n")
        text = (text + "\n\n" if text else "") + f"{START}\n{body}\n{END}"
    text = text + "\n" if text else ""
    if text == before:
        return "unchanged"
    backup(path)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return "removed" if remove else "written"


def config_dirs(given: list) -> list:
    if given:
        return [os.path.expanduser(d) for d in given]
    scripts = memex_scripts()
    out = []
    for d in [os.path.expanduser("~/.claude")] + sorted(glob.glob(os.path.expanduser("~/.claude-*"))):
        hooks = read_json(os.path.join(d, "settings.json")).get("hooks") or {}
        cmds = [h.get("command") for arr in hooks.values() for e in arr for h in e.get("hooks", [])]
        if any(is_memex(c, scripts) or is_ours(c) for c in cmds):
            out.append(d)
    # a machine with neither yet: the default config dir
    return out or [os.path.expanduser("~/.claude")]


def status(cfg: str) -> list:
    hooks = read_json(os.path.join(cfg, "settings.json")).get("hooks") or {}
    cmds = [h.get("command") for arr in hooks.values() for e in arr for h in e.get("hooks", [])]
    scripts = memex_scripts()
    mpath = os.path.expanduser("~/.claude.json") if os.path.realpath(cfg) == os.path.realpath(os.path.expanduser("~/.claude")) \
        else os.path.join(cfg, ".claude.json")
    m = (read_json(mpath).get("mcpServers") or {}).get(NAME) or {}
    try:
        md = open(os.path.join(cfg, "CLAUDE.md"), encoding="utf-8").read()
    except OSError:
        md = ""
    return [f"{cfg}",
            f"  hooks         loom {sum(map(is_ours, cmds))}, memex direct {sum(is_memex(c, scripts) for c in cmds)}",
            f"  MCP lessons   {'loom' if 'mcp_server.py' in json.dumps(m) else (m.get('type') or 'none')}",
            f"  CLAUDE.md     {'loom section' if START in md else ('hand-written section' if HEADING in md else 'none')}"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config-dir", action="append", default=[])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--user-name", default=os.environ.get("LOOM_USER_NAME") or "the user")
    a = ap.parse_args()
    if not os.path.isfile(os.path.join(env.MEMEX_HOOKS, "manifest.json")):
        print(f"no memex at {env.MEMEX}: coordination only, no memory (MEMEX_CORE points elsewhere)")
    dirs = config_dirs(a.config_dir)
    for d in dirs:
        if a.check:
            print("\n".join(status(d)))
            continue
        print(d)
        print("  hooks        ", set_hooks(d, a.remove))
        print("  MCP lessons  ", set_mcp(d, a.remove))
        print("  CLAUDE.md    ", set_instructions(d, a.remove, a.user_name))
    return 0


if __name__ == "__main__":
    env.utf8_stdio()
    raise SystemExit(main())
