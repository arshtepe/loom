# GitHub Copilot

memex works with GitHub Copilot in three places: Copilot CLI, the Copilot agent in VS Code, and the Copilot plugin
for JetBrains IDEs (WebStorm, IntelliJ, ...). Install on a machine that already runs the memory server (or uses
another machine's, docs/other-devices.md):

    python3 adapters/install_copilot.py            # safe to rerun; --check reports, --remove undoes

Then restart Copilot CLI, VS Code and the IDE.

## What each one gets

| | Copilot CLI | VS Code agent | JetBrains |
|---|---|---|---|
| memory tools (`lessons_recall`, `lesson_record`, ...) | yes | yes | yes |
| standing rules at session start | yes | yes | no |
| memories for each prompt | after the first tool call | after the first tool call | no |
| rules before an action (push, deploy), path locks | yes | yes | no |
| instructions to recall and record | yes | yes | yes |

Copilot CLI and VS Code's Copilot agent read the same Copilot home (`~/.copilot`, or `$COPILOT_HOME`):
`hooks/memex.json`, the `lessons` server in `mcp-config.json`, and a marked section in `copilot-instructions.md`.
JetBrains reads `~/.config/github-copilot/intellij/mcp.json` and `global-copilot-instructions.md` there
(Windows: `%LOCALAPPDATA%\github-copilot\intellij`). JetBrains runs hooks only from each repository's
`.github/hooks/`, so it gets no hooks from this installer.

## How it differs from Claude Code

- **Prompt memories arrive late.** Copilot ignores what a prompt hook prints. `adapters/copilot.py` keeps the prompt's
  memories and hands them over with the first tool result of that turn (postToolUse `additionalContext`, at most
  10 KB). A reply that uses no tool gets none, which is why the instructions ask the agent to call `lessons_recall`
  at the start of a task.
- **A held action is a refusal.** Where Claude Code stops a call and shows the memory, Copilot gets
  `permissionDecision: "deny"` with the memory as the reason; the agent reads it and calls again.
- **No memory-picker agent.** While the selector model is down, a Claude Code session is asked to spawn the
  memory-picker agent. A Copilot session (MEMEX_CLIENT=copilot, sent by the adapter) gets the embedding shortlist and
  a pointer to `lessons_recall` instead, and is never held waiting for a spawn.
- **Stop checks are not wired.** The Claude Code stop hooks read Claude transcripts.

## Token

No token goes into any Copilot config file. Copilot can only send fixed headers to an HTTP MCP server, so
`mcp_server.py` runs as a local (stdio) MCP server and forwards each message to the memory server, reading the
token the way the hooks do (`hooks/server_auth.py`: `~/.memex/token`, or `.server_token` on a device using another
machine's server) and adding the session's memory domain from the folder it starts in.

## Checking it

    python3 adapters/install_copilot.py --check
    echo '{"session_id":"t","cwd":"'"$PWD"'","source":"startup"}' | python3 adapters/copilot.py SessionStart | head -c 300

In Copilot CLI, `/mcp` lists the `lessons` server; ask "what do you remember about this repo?" to see a recall.
Sources for the hook and MCP formats: docs.github.com/en/copilot/reference/hooks-reference,
docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers,
code.visualstudio.com/docs/agents/reference/mcp-configuration (read 2026-12-14).
