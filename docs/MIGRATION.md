# Moving a memex machine to loom

For the Claude Code session doing it, on a machine where memex already runs with its own hooks and MCP entry (the
layout before 2026-12-15: session coordination, shared resources and the jobs board inside the memex server). After
this the agents talk to loom, memex is memory only, and nothing about the stored memories changes except
the paths of the tools that moved.

Work through the steps in order and verify each before the next. Every step says how to undo it. Do not read
`.env`, `~/.memex/token`, `.llm_key` or anything under `secrets/`; nothing here needs them.

## What changes and what does not

| | Before | After |
|---|---|---|
| Memories, their ids, confidence, sync | memex | unchanged; one in-place rewrite of tool paths (step 4) |
| Hooks in `<config>/settings.json` | one entry per memex script | one `loom/hook.py <Event>` per event; other tools' hooks (e.g. agentflow) untouched |
| MCP server `lessons` | HTTP to the memex gate on 8765 | stdio `loom/mcp_server.py`, same name, same tool names |
| `path_lock`, `checkout_status`, `status_set`, `sessions_active`, `resource_*` | memex server, state in the Docker volume | loom, state in `~/.loom/state/` |
| `tools/prwatch.py`, `workspace.py`, `resource.py`, `jobs.py`, `session_copy.py` | `~/.memex/memex/tools/` | `~/.loom/tools/` |
| `resources.json`, `policy.json` | memex repo root | `~/.loom/config/` (per machine, not tracked) |
| `~/.memex/workspaces/config.json`, `~/.memex/prwatch/` | | same place, untouched |
| Codex / Copilot hooks and MCP | memex `hooks/codex.py`, `hooks/copilot.py`, `tools/mcp_bridge.py` | `loom/adapters/`, `mcp_server.py` |
| Coordination between machines over the LAN (a device using another machine's server) | supported | dropped: each machine coordinates its own sessions |

## 0. Look before touching anything

    sw_vers 2>/dev/null || ver                      # which machine and OS
    git -C ~/.memex/memex status -sb                # branch, and any local changes (another session's?)
    git -C ~/.memex/memex log -1 --oneline
    curl -s -m 3 localhost:8765/health              # the memory server answers
    ls ~/.claude* -d; ls ~/.codex ~/.copilot 2>/dev/null

Call `sessions_active` and `checkout_status(~/.memex/memex)`. If another session is working in `~/.memex/memex`, or
`git status` shows changes you did not make, stop and tell the user who is there; the hooks of every session run from
that checkout. Note which Claude config dirs exist (`~/.claude`, `~/.claude-<account>`) and whether Codex or Copilot
are set up: `install.py --check` and the adapters' `--check` report what they find later.

Copy what this machine customised, so nothing is lost when the files move:

    cp ~/.memex/memex/resources.json /tmp/memex-resources.json 2>/dev/null
    cp ~/.memex/memex/policy.json /tmp/memex-policy.json 2>/dev/null

## 1. Get loom

    git clone git@github-private:arshtepe/loom.git ~/.loom

(No GitHub access on this machine: the user brings a `git bundle` and you `git clone <bundle> ~/.loom`,
then `git remote set-url origin git@github-private:arshtepe/loom.git`.)

Put the machine's own settings where loom reads them (not tracked; without them it uses the shipped
`*.example.json`):

    cp /tmp/memex-resources.json ~/.loom/config/resources.json
    cp /tmp/memex-policy.json ~/.loom/config/policy.json
    python3 ~/.loom/tools/resource.py status          # lists this machine's resources

Undo: `rm -rf ~/.loom`.

## 2. Carry over live holds (optional, only while jobs are running)

Claims expire within two hours and the jobs board rebuilds itself, so this matters only when a long job holds a
resource right now (`resources_status` shows holders). Copy the state out of the old server before it is replaced:

    C=$(docker compose -f ~/.memex/memex/docker-compose.yml ps -q lessons)
    mkdir -p ~/.loom/state
    docker exec -i "$C" cat /data/resources-state.json > ~/.loom/state/resources.json
    docker exec -i "$C" cat /data/locks.json > ~/.loom/state/locks.json
    docker exec -i "$C" cat /data/presence.json > ~/.loom/state/presence.json

Check each file is valid JSON (`python3 -m json.tool <file> >/dev/null`). A job started with the old
`~/.memex/memex/tools/resource.py run` keeps renewing its hold against the old server until it ends; tell the user
which jobs those are.

## 3. Update memex and switch the entry point

These two go back to back: between them, running sessions have memory but no coordination.

    cd ~/.memex/memex && git pull --ff-only            # or: git pull --ff-only <bundle> main
    ls hooks/manifest.json                              # the memory hooks loom runs
    python3 ~/.loom/install.py --user-name <the user's name>
    python3 ~/.loom/install.py --check

`--check` must show, for every config dir: `hooks loom 7, memex direct 0`, `MCP lessons loom`,
`CLAUDE.md loom section`. Hook changes reach running sessions at once; the MCP change reaches new sessions
(running ones keep their HTTP connection to memex until they restart, which still works for memory tools).

Codex and Copilot, if step 0 found them:

    python3 ~/.loom/adapters/install_codex.py && python3 ~/.loom/adapters/install_codex.py --check
    python3 ~/.loom/adapters/install_copilot.py && python3 ~/.loom/adapters/install_copilot.py --check

Codex asks once to trust the changed hooks (Settings > Hooks, or /hooks); say so to the user.

Undo: `python3 ~/.loom/install.py --remove` puts memex's own hooks and HTTP MCP entry back (from the
memex manifest); every file changed also has a `.bak-loom-<time>` copy next to it. Then `git -C ~/.memex/memex
checkout <the commit from step 0>` if the old memex is needed too.

## 4. Deploy the memex server

    cd ~/.memex/memex && tools/deploy.sh

It runs the full test suite first (5 to 8 minutes; the Mac must stay awake) and replaces the server only if it passes.
On Windows, follow the PC deploy in memex's docs (build without BuildKit over ssh).

On its first start the new server rewrites, once, the active memories that name a moved tool
(`~/.memex/memex/tools/prwatch.py` becomes `~/.loom/tools/prwatch.py`, and so on; migrations.py). Ids,
confidence and history stay; the change syncs to paired machines, and a machine that already received it changes
nothing. Check:

    docker logs "$(docker compose -f ~/.memex/memex/docker-compose.yml ps -q lessons)" 2>&1 | grep "migration tool-paths"

It prints how many memories changed (10 on the first machine of 2026-12-15, 0 on a machine that got them by sync).

## 5. Verify in a new session

Start a new Claude Code session (the MCP change needs one) and check, citing what you see:

1. The start block has `# Memories from past sessions` and, when others are active, `## Other sessions on this machine`.
2. `tools/list` has both `path_lock` and `lessons_recall`: call `sessions_active` and `lessons_get` on any id.
3. Coordination: two sessions writing one file in a scratch repo under `~` (not `/tmp`, which the guard skips): the
   second gets `BLOCKED`.
4. `python3 ~/.loom/tools/resource.py status` lists the resources from `config/resources.json`.
5. `MEMEX_CORE=~/.memex/memex ~/.loom/run_tests.sh` ends with `ALL PASSED`.

## 6. Update what still names the old paths

- `~/.claude*/CLAUDE.md`: install.py replaced the "Other sessions" section; search the rest for
  `.memex/memex/tools/(prwatch|workspace|resource|jobs|session_copy)` and change it to `.loom/tools/`.
- Scheduled tasks and skills (`~/.claude/scheduled-tasks/*/SKILL.md`, `~/.claude/skills/*/SKILL.md`): same search.
- Scripts the user runs by hand or from a scheduler (Windows Task Scheduler, cron) that call
  `~/.memex/memex/tools/jobs.py` or `resource.py`: same change; list them for the user rather than editing their
  scripts unasked.

## 7. Report

Tell the user, in a few lines: which config dirs and clients were switched, the `--check` output, how many memories
the migration changed, the tests that passed, anything left for them (Codex hook trust, scripts that still name an old
path), and the undo command.
