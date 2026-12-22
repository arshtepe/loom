"""Where things are. Loom runs on the host (hooks and the per-session MCP server), Python 3.9+, standard
library only. Its state is JSON files under STATE (one file lock each, see filestate.py); memory is the memex server,
reached through the memex checkout's hooks/server_auth.py (token, domain header)."""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.environ.get("LOOM_STATE_DIR") or os.path.join(ROOT, "state")
CONFIG = os.path.join(ROOT, "config")
MEMEX = os.environ.get("MEMEX_CORE") or os.path.expanduser("~/.memex/memex")
MEMEX_HOOKS = os.path.join(MEMEX, "hooks")
USER_NAME = os.environ.get("LOOM_USER_NAME") or "the user"     # how coordination messages name the person
LOCAL_DEVICE = os.environ.get("LESSONS_DEVICE_NAME", "this-mac")


def utf8_stdio() -> None:
    """Read and write UTF-8 on stdin, stdout and stderr; every script calls this first. Windows opens them in the
    machine's code page: until 2026-12-22 a prompt with an accent reached memory garbled there, and one with a curly
    quote or Cyrillic carried broken characters that the memory server refused, so it got no memories."""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):             # replaced in a test, already read from, or no console
            pass


def state_file(name: str) -> str:
    """A file in STATE. The folder is this user's only (0700): it holds other sessions' prompts and commands."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    try:
        os.chmod(STATE, 0o700)
    except OSError:
        pass
    return os.path.join(STATE, name)


def config_file(name: str) -> str:
    """config/<name>, this machine's own copy (not tracked), or the shipped config/<name without .json>.example.json."""
    own = os.path.join(CONFIG, name)
    return own if os.path.exists(own) else os.path.join(CONFIG, name.replace(".json", ".example.json"))


def use_memex() -> bool:
    """Put the memex checkout's hooks and tools on sys.path (memory: its MCP bridge, the account a session runs under).
    False when there is no memex checkout: coordination works on its own, memory is simply not there."""
    if not os.path.isdir(MEMEX_HOOKS):
        return False
    for p in (MEMEX, MEMEX_HOOKS):
        if p not in sys.path:
            sys.path.append(p)
    return True
