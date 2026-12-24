# loom: reference for developers and AI agents

Humans start with [README.md](README.md). Installing on a new machine: [docs/SETUP.md](docs/SETUP.md). Moving a
machine where memex runs on its own: [docs/MIGRATION.md](docs/MIGRATION.md). Both are written for the Claude Code
session doing the work. Codex, Copilot and Antigravity details: [docs/codex.md](docs/codex.md), [docs/copilot.md](docs/copilot.md),
[docs/antigravity.md](docs/antigravity.md).

## How it works

```
Claude Code / Codex / Copilot / Antigravity
   │  every hook event                          │  tools (stdio MCP, one process per session, named `lessons`)
   ▼                                            ▼
 hook.py <Event>                              mcp_server.py
   ├─ loom's checks (loom/guards.py)            ├─ loom's tools: path_lock, checkout_status, status_set,
   │    resource held? another session's file      │   sessions_active, resource_acquire / release / status
   │    or checkout? background job → board        └─ every other tool forwarded to memex (memex tools/mcp_bridge.py)
   ├─ memex's memory hooks (its hooks/manifest.json), in parallel, answers merged
   └─ the session board at start, presence on each prompt, release at session end
            │
            ▼
 state/ (JSON files, one file lock each): locks, presence, jobs; queue-*: the queue server's own
```

Memex is optional. Without a memex checkout (`~/.memex/memex`, or `MEMEX_CORE`) loom runs its own checks and tools
only. With it, the agent sees one hook and one tool list that cover both.

## Layout

| Path | What |
|---|---|
| `hook.py` | every hook event: `python3 hook.py <Event>`; merges answers (exit 2 stops a call, Stop blocks and contexts join) |
| `mcp_server.py` | the per-session stdio MCP server; caches memex's tool list for when memex is down |
| `install.py` | wires loom into Claude Code config dirs (`settings.json`, `.claude.json`, `CLAUDE.md`); `--check`, `--remove` |
| `instructions.md` | the `CLAUDE.md` section install.py adds (`{user}` becomes `--user-name`) |
| `loom/` | `env`, `filestate` (locked JSON files), `locks`, `presence`, `resources` (how to ask for a shared resource), `queue_server` and `queue_client` (the one process that owns those locks and the line, and how it is reached and started), `old_lines` (the files that held them before, while old jobs still use them), `procs` (is that process still running), `jobs`, `coordination` (texts and tools), `guards`, `shell_writes` (what a shell command changes), `pathkey`, `redaction` |
| `adapters/` | `codex.py`, `copilot.py`, `antigravity.py` and their installers (`~/.codex`; Copilot CLI, VS Code, JetBrains; a plugin in `~/.gemini/config/plugins/loom`) |
| `tools/` | `workspace.py` (checkout pool), `prwatch.py` (watch PRs), `resource.py` (hold a resource around a command), `jobs.py` (put a job on the board), `session_copy.py` |
| `config/` | `*.example.json`: `policy` (per-branch repos), `resources` (capacities, command patterns), `workspaces`; a machine's own copy without `.example` (not tracked) wins |
| `tests/` | `./run_tests.sh` (`MEMEX_CORE` points at a memex checkout for the memory parts) |

Python 3.9+, standard library only: macOS's system python runs the hooks, so no 3.10 syntax without
`from __future__ import annotations`. Any failure in loom's own part allows the tool call; exit codes are only 0 and 2.

## Coordination rules (loom/locks.py)

| Denial | When |
|---|---|
| `same_file` | another session edited this exact file in the last 10 minutes |
| `busy_checkout` | a branch-changing git command while another session is active in the checkout |
| `stage_all` | `git add -A` / `commit -a` while another session is active there |
| `switching` | another session's branch change is in progress here |
| `drift` | the checkout is on another branch than this session last worked on (shown once) |
| `exclusive` | another session holds an exclusive `path_lock` |
| `per_branch` | repos `config/policy.json` marks per branch: join with `path_lock` before editing |

## Tests

    MEMEX_CORE=~/.memex/memex ./run_tests.sh
