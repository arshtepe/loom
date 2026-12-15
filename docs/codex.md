# OpenAI Codex

memex works with Codex: the CLI, the desktop app and the IDE extension all read `~/.codex` (or `$CODEX_HOME`).
On a machine that runs the memory server (or uses another machine's, docs/other-devices.md):

    python3 adapters/install_codex.py            # safe to rerun; --check reports, --remove undoes

Then trust the memex hooks once (Codex app: Settings > Hooks; CLI: `/hooks`) and restart Codex. Codex skips a new
or changed hook until it is trusted.

## What it gets

Codex hooks follow Claude Code's contract, so Codex gets nearly everything Claude Code does:

| | Codex |
|---|---|
| memory tools (`lessons_recall`, `lesson_record`, ...) | yes, server `lessons` |
| standing rules at session start | yes |
| memories for each prompt, before it starts | yes |
| rules before an action (push, deploy), path locks | yes, for shell commands and `apply_patch` |
| stop checks | no (they read Claude Code transcripts) |
| memory-picker agent while the selector is down | no: the embedding shortlist and `lessons_recall` instead |

Files: `hooks.json` (four entries running `adapters/codex.py`; other hooks there are kept), a marked
`[mcp_servers.lessons]` block in `config.toml`, and a marked section in `AGENTS.md` (or `AGENTS.override.md` when
that one is in use, since Codex then reads only it). `config.toml` is backed up before the first change.

## How it differs from Claude Code

`adapters/codex.py` runs the memex hook unchanged and passes its output and exit code through. It sets
MEMEX_CLIENT=codex (no ask to spawn the memory-picker agent), drops `transcript_path` (the hooks read Claude Code
transcripts; Codex's format differs and is documented as unstable, so prompt selection gets no conversation context),
and turns `apply_patch` into an `Edit` of the first patched file so path locks apply. Codex caps SessionEnd hooks at
3 s.

The `lessons` server is `mcp_server.py`, as for Copilot (docs/copilot.md): no token goes into `config.toml`.

## Checking it

    python3 adapters/install_codex.py --check
    codex mcp list                                   # lessons ... enabled
    codex exec --dangerously-bypass-hook-trust -s read-only "what do you remember about this repo?" < /dev/null

`logs/hooks.jsonl` shows session_start, user_prompt, path_guard and session_end rows with the Codex session id.
Formats from learn.chatgpt.com/docs/hooks, /docs/extend/mcp and /docs/agent-configuration/agents-md (read
2026-12-14); tested with codex-cli 0.177.4.
