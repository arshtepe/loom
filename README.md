# loom

The entry point coding agents talk to. Claude Code (and, through adapters, OpenAI Codex and GitHub Copilot) runs one
hook and one MCP server, both from here:

- **Memory** comes from [memex](https://github.com/arshtepe/memex) (`~/.memex/memex`): `hook.py` runs the memory hooks
  memex declares in its `hooks/manifest.json`, and `mcp_server.py` forwards every memory tool (`lessons_recall`,
  `lesson_record`, ...) to the memex server.
- **Coordination between sessions** is this repo's own, on local files (`state/`, one file lock each), with no server:
  - sessions sharing a checkout: same-file edits, branch switches and `git add -A` over another session's work are
    stopped (`path_lock`, `checkout_status`, `status_set`, `sessions_active`);
  - shared machine resources such as the GPU or the LAN model box: first-come holds with a queue (`resource_acquire`,
    `tools/resource.py run`);
  - the background-jobs board: what other sessions run on this machine, shown when a session starts one;
  - the session board at session start.
- **Tools**: `tools/workspace.py` (a pool of checkouts in `~/.memex/workspaces`, used when its config exists),
  `tools/prwatch.py` (watch PRs until every CI result and review comment is handled), `tools/session_copy.py`
  (copy CLI sessions to another machine), `tools/jobs.py` (put a job no session started on the board).

memex works alone too (its own hooks and HTTP MCP entry); installing this replaces them with the entries here.
The MCP server keeps the name `lessons`, so tool names stay `mcp__lessons__*`.

## Layout

    hook.py               every hook event: python3 hook.py <Event>
    mcp_server.py         the per-session stdio MCP server
    install.py            wires hook.py and mcp_server.py into Claude Code (settings.json, .claude.json, CLAUDE.md)
    instructions.md       the CLAUDE.md section install.py adds
    loom/                 env, filestate (locked JSON files), locks, presence, resources, jobs, coordination, guards
    adapters/             codex.py, copilot.py and their installers (Codex: ~/.codex, Copilot CLI / VS Code / JetBrains)
    tools/                workspace.py, prwatch.py, resource.py, jobs.py, session_copy.py
    config/               *.example.json: policy (per-branch repos), resources (capacities), workspaces; a machine's own
                          copy without .example (not tracked) wins
    docs/                 MIGRATION.md (from memex alone), codex.md, copilot.md
    tests/                ./run_tests.sh

Python 3.9+ and the standard library only (macOS system python runs the hooks). Needs the memex checkout for its shared
helpers (`pathkey`, `shell_writes`, `redaction`, `server_auth`, `mcp_bridge`); `MEMEX_CORE` points elsewhere.

## Install

Moving an existing memex setup over: follow [docs/MIGRATION.md](docs/MIGRATION.md). On a new machine, after memex's
docs/SETUP.md:

    git clone git@github-private:arshtepe/loom.git ~/.loom
    python3 ~/.loom/install.py --user-name <your name>
    python3 ~/.loom/install.py --check

Codex and Copilot, when used: `python3 adapters/install_codex.py`, `python3 adapters/install_copilot.py`.

## Tests

    MEMEX_CORE=~/.memex/memex ./run_tests.sh
