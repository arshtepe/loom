"""The checks at a tool call (hook.py PreToolUse) and at a prompt (UserPromptSubmit), on the local stores.

- resource_wait: a shell command that needs a declared resource another session holds is stopped with how to queue.
- lock_check: stop a session from editing, or switching the branch of, a folder another session is working in. Edits
  lease the edited file; git commands that move HEAD or rewrite the tree need the whole checkout. Allowed work is
  leased for this session as a side effect, so a session that simply works in a folder is protected without ever
  calling path_lock. Conservative on purpose: Edit/Write/NotebookEdit, git subcommands and the common shell ways of
  writing a file (shell_writes.py); a script that writes files on its own is not seen.
- job_started / job_ended: every background Bash call is a job on the board until its completion notice.

Each returns what to say; hook.py decides exit codes. Any error here allows the call: a guard that can wedge a session
is worse than none.
"""
from __future__ import annotations

import os
import re
import subprocess

from loom import coordination, env, jobs, locks, pathkey, resources
from loom.redaction import redact                 # no secrets from a command onto the board
from loom.shell_writes import bash_targets, resolve

_DEFAULT_SKIP = ["/dev/", "/tmp/", "/private/tmp/", "/private/var/", "/var/folders/", "C:/Windows/"]
for _v in ("TEMP", "TMP", "TMPDIR"):                       # the OS temp dir, whatever it is called here
    if os.environ.get(_v):
        _DEFAULT_SKIP.append(pathkey.canon(os.environ[_v]).rstrip("/") + "/")
SKIP_PREFIXES = tuple(pathkey.key(p) for p in os.environ.get("LESSONS_GUARD_SKIP", ",".join(_DEFAULT_SKIP)).split(",") if p)
RESOURCE_TOOL = os.path.join(env.ROOT, "tools", "resource.py")
_git_cache: dict = {}


def repo_of(path: str) -> tuple:
    """(root, remote, branch) for the git checkout containing path, or ('', '', '') outside one."""
    d = path if os.path.isdir(path) else os.path.dirname(path)
    while d and not os.path.isdir(d):
        d = os.path.dirname(d)
    if not d:
        return "", "", ""
    if d in _git_cache:
        return _git_cache[d]

    def g(*a: str) -> str:
        try:
            return subprocess.run(["git", "-C", d, *a], capture_output=True, timeout=1, encoding="utf-8",
                                  errors="replace").stdout.strip()
        except Exception:  # noqa: BLE001
            return ""
    root = g("rev-parse", "--show-toplevel")
    out = (root, g("config", "--get", "remote.origin.url"), g("rev-parse", "--abbrev-ref", "HEAD")) if root else ("", "", "")
    _git_cache[d] = out
    return out


def skipped(path: str) -> bool:
    k = pathkey.key(path)
    return not path or k in ("/",) or bool(re.match(r"^[a-z]:/?$", k)) or k.startswith(SKIP_PREFIXES)


def lock_targets(tool: str, inp: dict, cwd: str) -> list:
    cwd = pathkey.canon(cwd)
    if tool in ("Edit", "Write", "MultiEdit"):
        # a Codex or Copilot patch (adapters/) names every file it touches in patch_files: check them all
        paths = [inp.get("file_path") or ""] + [p for p in inp.get("patch_files") or [] if isinstance(p, str)]
        raw = [(resolve(p, cwd), "edit", tool) for p in dict.fromkeys(paths) if p]
    elif tool == "NotebookEdit":
        raw = [(resolve(inp.get("notebook_path") or "", cwd), "edit", tool)]
    elif tool == "Bash":
        raw = bash_targets(inp.get("command") or "", cwd)
    else:
        raw = []
    targets, seen = [], set()
    for path, op, why in raw:
        if skipped(path):
            continue
        root, remote, branch = repo_of(path)
        if not root:
            continue
        root = pathkey.canon(root)
        # the exact file for edits: two sessions in one folder on different files do not interrupt each other
        tpath = root if op in ("branch", "stage_all") else pathkey.canon(path)
        if (tpath, op) in seen:
            continue
        seen.add((tpath, op))
        targets.append({"path": tpath, "op": op, "root": root, "remote": remote, "branch": branch, "why": why})
    return targets


def lock_check(session: str, tool: str, inp: dict, cwd: str) -> str:
    """"" to allow, else the message that stops the call."""
    targets = lock_targets(tool, inp, cwd)
    if not targets:
        return ""
    r = locks.check((session or "")[:12], targets)
    if r["allowed"]:
        return ""
    return "\n\n".join(coordination.denial_text(d) for d in r["denials"]) or \
        "BLOCKED: another Claude session is working in this path."


def resources_needed(command: str, config: dict) -> list:
    """Declared resources whose `commands` patterns this shell command matches, unless it already queues for that
    resource itself (resource.py run <name>)."""
    out = []
    for name, spec in (config.get("resources") or {}).items():
        if re.search(r"resource\.py\s+run\s+" + re.escape(name) + r"\b", command):
            continue
        for pat in spec.get("commands") or []:
            try:
                if re.search(pat, command):
                    out.append(name)
                    break
            except re.error:
                continue
    return out


def held_by_others(status: dict, session: str) -> list:
    """Holders of a resource status row that are not this session (ids compare on their first 8 characters)."""
    me = (session or "")[:8]
    return [h for h in status.get("holders") or [] if not me or (h.get("session") or "")[:8] != me]


def resource_wait(session: str, command: str) -> str:
    """The message when the command needs a resource another session holds right now, else ""."""
    for name in resources_needed(command, resources.config()):
        row = next((x for x in resources.status(name) if x.get("resource") == name), {})
        others = held_by_others(row, session)
        if others:
            h = others[0]
            return (f"WAIT: `{name}` is held by session {h.get('session', '?')[:8]} for {h.get('held_min', '?')} min: "
                    f"{h.get('purpose') or 'no purpose given'}. Running this now would break their run and yours.\n"
                    f"Queue for it instead; this waits, holds it while the command runs and releases it after:\n"
                    f"  python3 {RESOURCE_TOOL} run {name} --session <your session id> --purpose \"<what>\" -- <the command>\n"
                    f"Tell {env.USER_NAME} if the wait matters.")
    return ""


def describe(inp: dict) -> str:
    cmd = " ".join(str(inp.get("command") or "").split())
    desc = " ".join(str(inp.get("description") or "").split())
    return f"{desc} (`{cmd[:80]}`)" if desc else f"`{cmd[:120]}`"


def _seen_file(session: str) -> str:
    return env.state_file(os.path.join("jobs_seen", re.sub(r"[^A-Za-z0-9_-]", "_", session)[:64]))


def job_started(session: str, tool_use_id: str, inp: dict, cwd: str) -> str:
    """Record a background Bash call as a job; return a note on what else runs here, or "" (nothing new to say)."""
    if not inp.get("run_in_background") or not session or not tool_use_id:
        return ""
    sess = session[:12]
    jobs.start(sess, tool_use_id[:64], redact(describe(inp))[:160], cwd)
    others = jobs.running(exclude=sess)
    ids = [j["id"] for j in others]
    path = _seen_file(sess)
    try:
        with open(path, encoding="utf-8") as fh:
            seen = set(fh.read().split())
    except OSError:
        seen = set()
    if not others or set(ids) <= seen:
        return ""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(" ".join(sorted(seen | set(ids))))
    except OSError:
        pass
    more = f"\n  - and {len(others) - jobs.SHOWN} more" if len(others) > jobs.SHOWN else ""
    return jobs.HEADING + "\n" + "\n".join(f"  - {j['line']}" for j in others[:jobs.SHOWN]) + more


NOTICE = re.compile(r"<tool-use-id>\s*([^<\s]+)\s*</tool-use-id>.*?<status>\s*([a-z_]+)\s*</status>", re.S | re.I)
FINAL = {"completed", "failed", "killed", "error", "stopped", "cancelled"}


def job_ended(text: str) -> bool:
    """End the job a completion notice is about. True when the notice named a finished job."""
    m = NOTICE.search(text or "")
    if not m or m.group(2).lower() not in FINAL:
        return False
    jobs.end(m.group(1)[:64])
    return True


