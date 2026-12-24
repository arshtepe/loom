"""What sessions see: the tools (path_lock, checkout_status, status_set, sessions_active, resource_*), the WAIT /
BLOCKED texts of the tool-call guard, and the session-start board. Plain functions over the stores (locks, presence,
resources, jobs); mcp_server.py and hook.py call them.

Sessions share checkouts freely (FE and BE, or two files in one folder). Only what interrupts another session is
stopped: same-file edits, branch changes while others work there, `git add -A` over someone else's work. See
locks.py.
"""
from __future__ import annotations

import os

from loom import env, jobs, locks, pathkey, presence, resources


WORKSPACES = os.path.join(env.ROOT, "tools", "workspace.py")
WORKSPACES_CONFIG = os.path.expanduser("~/.memex/workspaces/config.json")


def who(session: str) -> str:
    p = presence.get(session)
    return presence.describe(p) if p else f"{session[:8]} (no status reported)"


def holder_lines(holders: list[dict]) -> list[str]:
    out = []
    for h in holders:
        bits = [who(h["session"])]
        if h.get("paths"):
            bits.append("editing " + ", ".join(pathkey.basename(p) for p in h["paths"][-4:]))
        for c in h.get("claims") or []:
            bits.append(f"{'EXCLUSIVE ' if c.get('exclusive') else ''}claim on {c['path']}" + (f": {c['purpose']}" if c.get("purpose") else ""))
        if h.get("idle_s") is not None:
            bits.append(f"last change {round(h['idle_s'] / 60)}m ago")
        out.append(" | ".join(bits))
    return out


def elsewhere() -> list[str]:
    """Where to do a branch of your own instead: the checkout pool when this machine has one configured, else the
    agent's own isolation (Claude Code's worktree, Codex and Copilot's workspaces) or a plain git worktree."""
    if os.path.exists(WORKSPACES_CONFIG):
        return [f"a free checkout of your own: python3 {WORKSPACES} acquire --repo <repo> --branch <branch> "
                "--session <your id> --purpose \"...\"",
                "or a worktree: git worktree add ../wt-<branch> <branch>"]
    return ["a worktree of your own: your agent's built-in one if it has it (Claude Code: EnterWorktree), "
            "else git worktree add ../wt-<branch> <branch>"]


def denial_text(d: dict) -> str:
    name, t = env.USER_NAME, d["type"]
    if t == "same_file":
        return (f"BLOCKED: {d['path']} was edited {round(d['ago_s'] / 60)}m ago by another Claude session:\n  - {who(d['by'])}\n"
                f"Two sessions editing one file overwrite each other. Work on other files meanwhile, or ask {name}; "
                f"this clears after ~{max(1, round(d['wait_s'] / 60))}m without edits from them.")
    if t == "switching":
        return (f"WAIT: another session is changing the branch of {d['root']} ({d.get('why') or 'git'}):\n  - {who(d['by'])}\n"
                f"The files here are changing under you. Retry in ~{max(1, d['wait_s'])}s, then check `git status` "
                f"and `git branch --show-current` before continuing.")
    if t == "drift":
        by = f"by {who(d['by'])}" if d.get("by") else f"outside this session (another session, or {name} by hand)"
        return (f"STOP AND CHECK: {d['root']} is now on branch `{d['to']}`, but you were working here on `{d['from']}`. "
                f"It was switched {by}.\nYour earlier changes were made on `{d['from']}`. Tell {name} before editing "
                f"here on `{d['to']}`. (Retrying proceeds; this is shown once.)")
    if t == "stage_all":
        return (f"BLOCKED: {d.get('why')} in {d['root']} would stage other sessions' unfinished work too:\n"
                + "\n".join(f"  - {l}" for l in holder_lines(d["holders"]))
                + "\nStage your own files by path instead: git add <file> ...")
    if t == "exclusive":
        return (f"BLOCKED: {d['path']} is claimed exclusively by another session:\n"
                + "\n".join(f"  - {l}" for l in holder_lines(d["holders"]))
                + f"\nAsk {name} before working there.")
    idle = [c for c in d.get("free_checkouts") or [] if not c.get("busy_by")]
    if t == "per_branch":
        lines = [f"PER-BRANCH CHECKOUT: {d['root']} is on `{d.get('branch')}`, and another session is working on that branch here"
                 + (f" ({d['why']})" if d.get("why") else "") + ":"]
        lines += [f"  - {l}" for l in holder_lines(d["holders"])]
        lines += ["", f"If your change belongs on `{d.get('branch')}` too, join it first: path_lock(session, \"{d['root']}\", \"<what you are doing>\"), then retry.",
                  "Otherwise do your branch elsewhere:"]
        lines += [f"  - {o}" for o in elsewhere()]
        lines += [f"  - another checkout nobody is working in: {c['root']} (on {c.get('branch') or '?'})" for c in idle[:4]]
        return "\n".join(lines)
    # busy_checkout
    lines = [f"WAIT: {d.get('why') or 'this git command'} would change the files under other sessions working in {d['root']}"
             + (f" (on `{d['branch']}`)" if d.get("branch") else "") + ":"]
    lines += [f"  - {l}" for l in holder_lines(d["holders"])]
    lines += ["", f"Do not force it. Options, ask {name} if unsure:",
              "  1. wait until they finish: a session stops counting here after 15m without changes, or when it ends"]
    opts = elsewhere()
    lines += [f"  {n}. {o}" for n, o in enumerate(opts, 2)]
    if idle:
        lines.append(f"  {len(opts) + 2}. or one of these checkouts nobody is working in:")
        lines += [f"       {c['root']}  (on {c.get('branch') or '?'})" for c in idle[:4]]
    return "\n".join(lines)


# ---- tools ------------------------------------------------------------------------------------------------------
def path_lock(session: str, path: str, purpose: str, exclusive: bool = False, ttl_minutes: int = 120,
              force: bool = False) -> str:
    r = locks.claim(session, path, purpose, ttl_minutes * 60, exclusive, force)
    if not r["granted"]:
        return ("Not claimed: " + r["path"] + " overlaps an exclusive claim or recent edits by another session:\n"
                + "\n".join(f"  - {who(b['session'])} | {b['path']}: {b.get('purpose') or ''}" for b in r["blocking"])
                + "\nA shared claim (exclusive=false) would still be granted.")
    presence.update(session[:12], status=purpose or None)
    return f"Claimed {r['path']} ({'exclusive' if exclusive else 'shared'}) for {ttl_minutes} min: {purpose}."


def path_unlock(session: str, path: str | None = None) -> str:
    r = locks.release(session, path)
    presence.clear_root(session[:12], path)
    return f"Released {len(r['claims'])} claim(s): " + (", ".join(r["claims"]) or "none held")


def path_locks() -> str:
    lines = [f"{'EXCLUSIVE' if c.get('exclusive') else 'shared'} {c['path']} by {who(c['session'])}"
             + (f": {c['purpose']}" if c.get("purpose") else "") for c in locks.listing()]
    for st in locks.status():
        lines.append(f"{st['root']} on `{st.get('branch')}`: " + "; ".join(holder_lines(st["working"])))
    return "\n".join(lines) or "Nobody is working in any known checkout right now."


def checkout_status(path: str, session: str | None = None) -> str:
    rows = locks.status(path, session)
    if not rows:
        return f"No session has been seen working in a checkout containing {path}; a branch switch would be allowed."
    out = []
    for st in rows:
        out.append(f"{st['root']} on `{st.get('branch')}`: branch switch {'ALLOWED now' if st['switch_allowed_now'] else 'would WAIT'}")
        out += [f"  - {l}" for l in holder_lines(st["working"])]
    return "\n".join(out)


def status_set(session: str, text: str) -> str:
    return "Status set: " + presence.describe(presence.update(session[:12], status=text))


def sessions_active() -> str:
    rows = presence.active()
    return "\n".join(r["line"] for r in rows) if rows else "No session has reported activity in the last 30 minutes."


def resource_text(r: dict) -> str:
    head = f"{r['resource']}: {r['used']}/{r['capacity']} in use" + (f" ({r['about']})" if r.get("about") else "")
    rows = [f"  held by {who(h['session'])} x{h['units']} for {h['held_min']} min"
            + (f": {h['purpose']}" if h.get("purpose") else "")
            + (f" (expires in {h['expires_in_min']} min unless renewed)" if h.get("expires_in_min") is not None else "")
            for h in r["holders"]]
    rows += [f"  waiting #{i + 1}: {who(q['session'])} x{q['units']}, {q['waiting_min']} min" + (f": {q['purpose']}" if q.get("purpose") else "")
             for i, q in enumerate(r["queue"])]
    if r.get("waiting", 0) > len(r["queue"]):
        rows.append(f"  and {r['waiting'] - len(r['queue'])} more waiting")
    return "\n".join([head] + rows)


def resource_acquire(session: str, resource: str, purpose: str, units: int = 1, ttl_minutes: int = 60) -> str:
    r = resources.acquire(session, resource, units, purpose, ttl_minutes * 60)
    if r.get("error"):
        return f"ERROR: {r['error']}"
    if r["granted"]:
        return (f"GRANTED{' (renewed)' if r.get('renewed') else ''}: {r['resource']} x{units} for {ttl_minutes} min. "
                f"Renew by calling again during long jobs; resource_release when done.\n\n{resource_text(r)}")
    return (f"WAIT: {r['resource']} has {r['free']} of {r['capacity']} free and you need {units}. You are #{r['position']} "
            f"in the queue. Do not start the job; tell {env.USER_NAME} who holds it, and ask again later to keep your place.\n\n"
            f"{resource_text(r)}")


def resource_release(session: str, resource: str = "") -> str:
    r = resources.release(session, resource or None)
    return f"released {', '.join(r['released']) or 'nothing'}" + (f"; left the queue for {', '.join(r['left_queue'])}" if r["left_queue"] else "") + \
        (f"; a job of this session still runs or waits on {', '.join(r['running'])} and keeps its place: stop the job to free it" if r["running"] else "")


def resources_status(resource: str = "") -> str:
    return "\n\n".join(resource_text(r) for r in resources.status(resource or None)) or "No resources declared or in use."


# ---- for tools/workspace.py: whole-checkout claims ----------------------------------------------------------------
def checkout_board(path: str, session: str | None = None) -> list[dict]:
    """Per checkout under `path`: who is working in it (recent changes, claims) plus `present`: sessions whose status
    line places them in it within the last 30 minutes. File activity lapses after 15 idle minutes, which is right for
    "may I switch this branch now" but too short for handing the checkout to a new session: on 2026-09-10 that listed
    a checkout as free twenty minutes after another session last worked there on its own branch."""
    me = (session or "")[:12] or None
    rows = locks.status(path, me) or [{"root": locks.norm(path), "branch": None, "working": [], "switch_allowed_now": True,
                                       "switching": None}]
    for r in rows:
        r["present"] = [{"session": e["session"], "line": e["line"]} for e in presence.active(exclude=me)
                        if e.get("root") and pathkey.key(e["root"]) == pathkey.key(r["root"])]
    return rows


def claim_checkout(session: str, path: str, purpose: str) -> dict:
    """Claim a checkout only if nobody is working in it; on success it is this session's place on the board."""
    r = locks.claim(session[:12], path or "/", purpose or "", None, False, False, True)
    if r["granted"] and purpose:
        presence.update(session[:12], status=purpose, root=r["path"])
    return r


def release_checkout(session: str, path: str | None) -> dict:
    r = locks.release(session[:12], path)
    r["left_checkout"] = presence.clear_root(session[:12], path)
    return r


# ---- session start and end ---------------------------------------------------------------------------------------
def board(session: str) -> str:
    """Loom's part of session start (memory's block above it prints the session id): other sessions,
    shared resources in use, background jobs on this machine."""
    me = (session or "")[:12]
    lines = ["Pass your session id as `session` to path_lock, path_unlock, status_set and resource_acquire."] if me else []
    rows = presence.active(exclude=me or None)
    if rows:
        held = locks.listing()
        lines.append("Other Claude sessions active in the last 30 minutes (do not switch branches or edit where they work):")
        for r in rows:
            mine = [h["path"] for h in held if h["session"] == r["session"]]
            lines.append(f"  - {r['line']}" + (f" | holds {', '.join(mine[:3])}" if mine else ""))
    busy = [r for r in resources.status() if r["holders"] or r["queue"]]
    if busy:
        lines.append("Shared resources in use (resource_acquire before a job that needs one; do not run it while held):")
        lines += ["  - " + resource_text(r).replace("\n", "\n    ") for r in busy]
    running = jobs.running(exclude=me or None)
    if running:
        lines.append(jobs.HEADING)
        lines += [f"  - {j['line']}" for j in running[:jobs.SHOWN]]
    return "\n".join(lines)


def session_end(session: str) -> dict:
    s = (session or "")[:12]
    if not s:
        return {}
    out = {"released": len(locks.release(s)["claims"]), "resources_released": resources.release(s)["released"],
           "jobs_ended": jobs.end_session(s)}
    presence.end(s)
    return out
