<p align="center">
  <img src="docs/images/banner.svg" alt="loom: one entry point that weaves your coding agents together" width="100%">
</p>

One entry point for your AI coding agents. Claude Code, OpenAI Codex, GitHub Copilot and Google Antigravity all talk
to loom, and loom makes sure several sessions on one computer work together instead of tripping over each other: two
sessions never edit the same file at once, nobody switches a branch under someone else, and a long job on the GPU is
not started twice. Paired with memex, a memory server for coding agents, it also brings each session the right memories. It
runs on your own computer, macOS or Windows, with nothing but Python.

## Get started

Paste this into Claude Code:

```text
Set up loom and memex for my coding agents on this machine. Clone https://github.com/arshtepe/loom into ~/.loom
(on Windows %USERPROFILE%\.loom) unless it is already there, then read docs/SETUP.md from it and follow it to the
end on your own: ask me its questions in one message, then do every step and run every check yourself. Never print
secrets, merge into my existing Claude Code config instead of replacing it, and ask me before installing any software.
```

It asks you a few questions once, installs memex (the memory) with your answers, and wires loom in on top. On a
computer where memex already runs, it moves it over instead (docs/MIGRATION.md).

## What you get

- Several sessions can work in one project at once. Same-file edits, branch switches and `git add -A` over someone
  else's unfinished work are stopped with a plain message saying who is there and what to do instead.
- Every session starts by seeing who else is working on this computer, where, and on what.
- Shared machines stay usable: a job that needs the GPU or a model server waits its turn instead of breaking the
  one already running.
- A session starting a long background job hears what else is running first.
- Pull requests are watched until every CI result and review comment is handled (`tools/prwatch.py`).
- With memex: every session also starts with your standing rules, gets the memories that fit each prompt, and the
  rules for a risky step (a push, a deploy) right before it.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works-light.svg" alt="Claude Code, Codex, Copilot and Antigravity call loom's hook and MCP server; loom asks memex for memory and keeps the coordination between sessions on this machine" width="100%">
</picture>

Each agent runs one hook (`hook.py`) at every step and talks to one MCP server (`mcp_server.py`, started per session).
Loom keeps who works where in small files on this computer, with a lock per file, so there is no server to run. When
memex is installed, the same hook runs memex's memory hooks and the MCP server passes memory tools through, so the
agent sees one set of tools. Layout and internals: [AGENTS.md](AGENTS.md).

## Good to know

Python 3.9 or newer, standard library only; macOS's built-in Python runs the hooks. Nothing leaves your computer:
loom has no server and no network calls of its own (memory goes to your own memex server).

Undo at any time with `python3 ~/.loom/install.py --remove`: it puts back what was there, and every file it changed
also has a dated backup next to it.
