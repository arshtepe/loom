# Google Antigravity

memex works with Google Antigravity: the app, its IDE and its CLI all load customizations from `~/.gemini/config`.
On a machine that runs the memory server (or uses another machine's, docs/other-devices.md):

    python3 adapters/install_antigravity.py            # safe to rerun; --check reports, --remove undoes

Then start a new Antigravity conversation. Additional options > MCP Servers lists `lessons`, and the plugin shows as
`loom` in the plugin settings, where it can be switched off like any other.

## What it gets

| | Antigravity |
|---|---|
| memory tools (`lessons_recall`, `lesson_record`, ...) | yes, server `lessons` |
| standing rules and the session board at the start | yes |
| memories for each prompt, before the model runs | yes |
| rules before an action (push, deploy), path locks | yes, for `run_command` and file writes; context arrives at the next model call |
| stop checks, handoff at the end | no (they read Claude Code transcripts; Antigravity has no session end event) |
| memory-picker agent while the selector is down | no: the embedding shortlist and `lessons_recall` instead |

Everything lives in one plugin folder, `~/.gemini/config/plugins/loom/`, so no file of the user's is edited:
`plugin.json`, `hooks.json` (three events through `adapters/antigravity.py`), `mcp_config.json` (the `lessons` server,
`mcp_server.py`, no token in the file) and `rules/AGENTS.md` (how to use the memory tools). If the global
`~/.gemini/config/mcp_config.json` already has a `lessons` server, the plugin brings none.

## How it differs from Claude Code

Antigravity's hooks are its own contract (its built-in skill `agy-customizations`, `docs/hooks.md`, read from
Antigravity 2.42): camelCase payloads, a strict JSON answer on stdout, no exit codes. `adapters/antigravity.py`
translates both ways:

- `SessionStart` runs the start hook and answers `{"injectSteps": [{"systemMessage": ...}]}`.
- `PreInvocation` fires before every model call. At `invocationNum` 0 (a new user message) it is the prompt hook,
  with `lastUserInput` as the prompt; later calls only hand over context kept since the last one and return in
  about 30 ms.
- `PreToolUse`: `run_command` becomes `Bash`; a file-changing tool, recognised by its name (`write_file`,
  `edit_file`, `write_to_file`, `replace_file_content`, `apply_patch`, ...), becomes `Write` or `Edit` of its `Path`
  or `TargetFile`, because the names differ between Antigravity's surfaces (the 2.42 app calls `read_file` with
  `Path`, its docs show `view_file` and `TargetFile`); other tools return at once. A stop becomes
  `{"decision": "deny", "reason": ...}`.
  Antigravity cannot add context at a tool call, so rules for the action are kept and injected at the next model
  call.
- It never answers `allow`: Antigravity documents a missing decision as allow, and a failing hook is treated the same
  way, so leaving the decision out keeps the user's own approval settings in charge. Any error answers `{}`.
- `transcriptPath` is dropped (the memory hooks read Claude Code transcripts) and `MEMEX_CLIENT=antigravity` keeps
  the server from asking for the memory-picker agent.
- There is no session end: the session's line on the board ages out.

## Checking it

    python3 adapters/install_antigravity.py --check

After one conversation, `state/antigravity/payloads.jsonl` has a line per hook call with the event, the tool name
and the argument keys (never values): the place to look when Antigravity renames a tool or a field. memex's
`logs/hooks.jsonl` shows the session_start and user_prompt rows with the conversation id.
