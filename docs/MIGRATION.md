# Moving a memex machine to loom (instructions for an LLM agent)

You are a Claude Code session asked to move this machine from memex alone to loom. Before: memex runs with its own
hooks and MCP entry, and its server also does session coordination, shared resources and the jobs board. After:
the agents talk to loom (`~/.loom`), memex is memory only, and the stored memories stay as they are except for the
paths of the tools that moved.

Read this whole file first, ask the questions in section 1, then do sections 2 to 9 in order. Every step ends with a
check you must actually run, and says how to undo it. Stop and tell the user when a check fails; do not work around it.

Ground rules:
- Never read a secret into the conversation: not `.env`, `~/.memex/token`, `.llm_key` or anything under `secrets/`.
  Nothing here needs them.
- Other sessions run their hooks from `~/.memex/memex` while you work. Do not pull, switch or reset it while another
  session is working there, and do not touch files you did not change.
- Merge into the user's Claude Code config, never replace it: `install.py` changes only its own entries and backs up
  every file it touches (`<file>.bak-loom-<time>`).
- Ask before installing any software.

## What changes and what does not

| | Before | After |
|---|---|---|
| Memories, their ids, confidence, sync | memex | unchanged; one in-place rewrite of tool paths (step 6) |
| Hooks in `<config>/settings.json` | one entry per memex script | one `loom/hook.py <Event>` per event; other tools' hooks untouched |
| MCP server `lessons` | HTTP to the memex gate on 8765 | stdio `loom/mcp_server.py`, same name, same tool names |
| `path_lock`, `checkout_status`, `status_set`, `sessions_active`, `resource_*` | memex server, state in the Docker volume | loom, state in `~/.loom/state/` |
| `tools/prwatch.py`, `workspace.py`, `resource.py`, `jobs.py`, `session_copy.py` | `~/.memex/memex/tools/` | `~/.loom/tools/` |
| `resources.json`, `policy.json` | memex repo root | `~/.loom/config/` (per machine, not tracked) |
| `~/.memex/workspaces/config.json`, `~/.memex/prwatch/` | | same place, untouched |
| Codex / Copilot hooks and MCP | memex `hooks/codex.py`, `hooks/copilot.py`, `tools/mcp_bridge.py` | `loom/adapters/`, `mcp_server.py` |
| Google Antigravity | not connected | optional: a plugin in `~/.gemini/config/plugins/loom` ([antigravity.md](antigravity.md)) |
| Instruction-like sentences in prompts ("don't push yet") | saved as short notes that any session in the project could be shown | not saved any more; `config/hooks.json` `constraint_capture` and `MEMEX_CONSTRAINT_CAPTURE` do nothing |
| Handoff notes written at compaction and session end | shown to every session in the project | shown only to the session that wrote them; notes saved on purpose still reach everyone |
| Embedding model (what memory search runs on) | `nomic-embed-text` on Ollama 0.33.3 | EmbeddingGemma 2 on a newer Ollama (step 7); the old vectors stay as the way back |
| Coordination between machines over the LAN (a device using another machine's server) | supported | dropped: each machine coordinates its own sessions |

## 1. Look, then ask the user

Look first, without asking:

    sw_vers 2>/dev/null || ver                      # which machine and OS
    git -C ~/.memex/memex status -sb                # branch, and any local changes (whose?)
    git -C ~/.memex/memex log -1 --oneline          # note it: the undo goes back here
    curl -s -m 3 localhost:8765/health              # the memory server answers
    ls -d ~/.claude*; ls -d ~/.codex ~/.copilot ~/.gemini/config 2>/dev/null

Call `sessions_active` and `checkout_status(~/.memex/memex)` (memex's own tools, still there). Note which Claude
config dirs have memex hooks, whether Codex or Copilot use memex, whether Antigravity is installed (`~/.gemini/config`),
which sessions are active, and whether `resources_status` shows a job holding a resource right now.

Then ask only these, in plain words, in one short message, and wait:

> Before I move your agents to loom, a few quick questions. Reply "defaults" to take what's in brackets.
>
> A. What name should the agents use for you in their messages? [the one your instructions use now]
> B. <N> other sessions are working right now. Switch now (they keep working; they get the new tools when they
>    restart), or wait until they are done? [switch now]
> C. I found <Codex / Copilot / Antigravity / none of the others>. Connect them to loom too? [yes]
> D. Switch memory search to the newer embedding model, EmbeddingGemma 2? A download of the model (about 300 MB) and
>    a newer Ollama image, and a few minutes to convert your memories; the old copy is kept. [yes]

If B is "wait", stop here and say what you will need to start again.

## 2. Save what this machine customised

The resource and per-branch settings move from memex to loom; copy them out before memex is updated:

    SAVE=$(mktemp -d)                                            # private to you (mode 700)
    cp ~/.memex/memex/resources.json "$SAVE/" 2>/dev/null
    cp ~/.memex/memex/policy.json "$SAVE/" 2>/dev/null

Check: the copies exist when the originals did (`ls "$SAVE"`).

## 3. Get loom

    git clone https://github.com/arshtepe/loom.git ~/.loom

Put the machine's own settings where loom reads them (not tracked; without them it uses the shipped
`*.example.json`):

    cp "$SAVE/resources.json" ~/.loom/config/resources.json
    cp "$SAVE/policy.json" ~/.loom/config/policy.json
    python3 ~/.loom/tools/resource.py status          # lists this machine's resources

Undo: `rm -rf ~/.loom`.

## 4. Carry over live holds (optional, only while jobs are running)

Claims expire within two hours and the jobs board rebuilds itself, so this matters only when a long job holds a
resource right now (`resources_status` showed holders in step 1). Copy the state out of the old server before it is replaced:

    C=$(docker compose -f ~/.memex/memex/docker-compose.yml ps -q lessons)
    mkdir -p ~/.loom/state
    docker exec -i "$C" cat /data/resources-state.json > ~/.loom/state/resources.json
    docker exec -i "$C" cat /data/locks.json > ~/.loom/state/locks.json
    docker exec -i "$C" cat /data/presence.json > ~/.loom/state/presence.json

Check each file is valid JSON (`python3 -m json.tool <file> >/dev/null`). A job started with the old
`~/.memex/memex/tools/resource.py run` keeps renewing its hold against the old server until it ends; tell the user
which jobs those are.

## 5. Update memex and switch the entry point

These two go back to back: between them, running sessions have memory but no coordination.

    cd ~/.memex/memex && git pull --ff-only            # or: git pull --ff-only <bundle> main
    ls hooks/manifest.json                              # the memory hooks loom runs
    python3 ~/.loom/install.py --user-name "<answer A>"
    python3 ~/.loom/install.py --check

`--check` must show, for every config dir: `hooks loom 7, memex direct 0`, `MCP lessons loom`,
`CLAUDE.md loom section`. Hook changes reach running sessions at once; the MCP change reaches new sessions
(running ones keep their HTTP connection to memex until they restart, which still works for memory tools).

Codex, Copilot and Antigravity (answer C; run only the lines for what is installed):

    python3 ~/.loom/adapters/install_codex.py && python3 ~/.loom/adapters/install_codex.py --check
    python3 ~/.loom/adapters/install_copilot.py && python3 ~/.loom/adapters/install_copilot.py --check
    python3 ~/.loom/adapters/install_antigravity.py && python3 ~/.loom/adapters/install_antigravity.py --check

Codex asks once to trust the changed hooks (Settings > Hooks, or /hooks); say so to the user. Antigravity loads the
plugin in its next new conversation.

Undo: `python3 ~/.loom/install.py --remove` puts memex's own hooks and HTTP MCP entry back (from the
memex manifest); every file changed also has a `.bak-loom-<time>` copy next to it. Then `git -C ~/.memex/memex
checkout <the commit noted in step 1>` if the old memex is needed too. Antigravity:
`python3 ~/.loom/adapters/install_antigravity.py --remove`.

## 6. Deploy the memex server

    cd ~/.memex/memex && tools/deploy.sh

It runs the full test suite first (5 to 8 minutes; the Mac must stay awake) and replaces the server only if it passes.
On Windows, follow memex's docs for deploying there.

On its first start the new server rewrites, once, the active memories that name a moved tool
(`~/.memex/memex/tools/prwatch.py` becomes `~/.loom/tools/prwatch.py`, and so on; migrations.py). Ids,
confidence and history stay; the change syncs to paired machines, and a machine that already received it changes
nothing. Check:

    docker logs "$(docker compose -f ~/.memex/memex/docker-compose.yml ps -q lessons)" 2>&1 | grep "migration tool-paths"

It prints how many memories changed (0 on a machine that already got them from a synced peer).

## 7. Switch to the new embedding model (answer D)

Skip this when D is "no", or when `docker exec "$(docker compose ps -q lessons)" printenv EMBED_MODEL` already prints
`embeddinggemma-2:270m`. It needs the memex from step 6. Sync sends memory text, never vectors, so paired machines can
switch at different times. What to expect: search quality about the same as before, slightly better on raw prompts
(numbers in memex `docs/embeddings.md`). While the memories are converted, prompts can be slower.

Run everything from `~/.memex/memex`, on Windows in Git Bash. Add lines to `.env` without printing the file: it holds
secrets.

1. Newer Ollama, still serving the old model:

       grep -q '^OLLAMA_TAG=' .env || printf '\nOLLAMA_TAG=0.40.22\n' >> .env
       docker compose up -d ollama
       docker exec "$(docker compose ps -q ollama)" ollama pull embeddinggemma-2:270m

   Check: `docker exec "$(docker compose ps -q ollama)" ollama list` shows both models.
2. Convert the memories into a new collection; the old one is only read:

       docker exec -i "$(docker compose ps -q lessons)" python - --target lessons_eg2 \
         --model embeddinggemma-2:270m < tools/reembed.py

   Check: the last line is JSON with `source` equal to `target`. If it was interrupted, run it again with `--catch-up`.
3. Point the server at it:

       grep -q '^EMBED_MODEL=' .env || printf 'EMBED_MODEL=embeddinggemma-2:270m\nLESSONS_COLLECTION=lessons_eg2\n' >> .env
       docker compose up -d ollama lessons

   Check: `docker exec "$(docker compose ps -q lessons)" printenv EMBED_MODEL LESSONS_COLLECTION` prints both new
   values, and `curl -s -m 3 localhost:8765/health` answers.
4. Copy what was saved during the switch: the command of 2 again, with `--catch-up` added.

   Check: a `lessons_recall` about something the user worked on recently returns memories.

Undo: take `EMBED_MODEL` and `LESSONS_COLLECTION` out of `.env`, then `docker compose up -d ollama lessons`. Memories saved
since the switch are only in the new collection: memex `docs/embeddings.md`, "Rolling back", copies them back.

## 8. Verify in a new session

Start a new Claude Code session (the MCP change needs one) and check, citing what you see:

1. The start block has `# Memories from past sessions` and, when others are active, `## Other sessions on this machine`.
2. `tools/list` has both `path_lock` and `lessons_recall`: call `sessions_active` and `lessons_get` on any id.
3. Coordination: two sessions writing one file in a scratch repo under `~` (not `/tmp`, which the guard skips): the
   second gets `BLOCKED`.
4. `python3 ~/.loom/tools/resource.py status` lists the resources from `config/resources.json`.
5. `MEMEX_CORE=~/.memex/memex ~/.loom/run_tests.sh` ends with `ALL PASSED`.

## 9. Update what still names the old paths

- `~/.claude*/CLAUDE.md`: install.py replaced the "Other sessions" section; search the rest for
  `.memex/memex/tools/(prwatch|workspace|resource|jobs|session_copy)` and change it to `.loom/tools/`.
- Scheduled tasks and skills (`~/.claude/scheduled-tasks/*/SKILL.md`, `~/.claude/skills/*/SKILL.md`): same search.
- Scripts the user runs by hand or from a scheduler (Windows Task Scheduler, cron) that call
  `~/.memex/memex/tools/jobs.py` or `resource.py`: same change; list them for the user rather than editing their
  scripts unasked.

## Report to the user

Tell the user, in a few lines: which config dirs and clients were switched, the `--check` output, how many memories
the migration changed, which embedding model it runs on now, the tests that passed, anything left for them (Codex hook trust, scripts that still name an old
path), and the undo command.
