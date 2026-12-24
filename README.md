<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.svg">
    <img src="docs/images/banner-light.svg" alt="loom: memory and teamwork for coding agents, whether you run one or many" width="100%">
  </picture>
</p>

Loom gives your AI coding agent a memory and a safety net, and keeps several agents from getting in each other's way.
You do not need several: it helps from the first one.

**With one agent**, each session starts with your rules, each prompt brings the memories that fit it, and your rules for
a push or a deploy show up right before it happens. Lessons from your corrections carry over to later sessions.

**With more**, whether that is two Claude Code windows or a mix of Claude Code, OpenAI Codex, GitHub Copilot and Google
Antigravity, they share that memory and work side by side: no two sessions edit the same file at once, nobody switches a
branch under someone else, and a long job on the GPU is not started twice.

It all runs on your own computer, macOS or Windows. Loom itself needs only Python; the memory comes from
[memex](https://github.com/arshtepe/memex), which setup installs with it.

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

Even with one agent (the memory parts come from memex):

- Every session starts with your standing rules, and every prompt brings the memories that fit it.
- Your rules for a risky step, such as a push or a deploy, arrive right before it.
- Lessons from your corrections carry over to later sessions, also when you switch to another agent.
- Pull requests are watched until every CI result and review comment is handled (`tools/prwatch.py`).

When more than one session is open:

- They can work in one project at once. Same-file edits, branch switches and `git add -A` over someone else's
  unfinished work are stopped with a plain message saying who is there and what to do instead.
- Every session starts by seeing who else is working on this computer, where, and on what.
- A job that needs the GPU or a model server waits its turn instead of breaking the one already running, also with
  hundreds of jobs in line. A job that crashes makes room at once.
- A session starting a long background job hears what else is running first.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works-light.svg" alt="Claude Code, Codex, Copilot and Antigravity call loom's hook and MCP server; loom asks memex for memory and keeps the coordination between sessions on this machine" width="100%">
</picture>

Each agent runs one hook (`hook.py`) at every step and talks to one MCP server (`mcp_server.py`, started per session).
Loom keeps who works where in small files on this computer, with a lock per file. Turns on the GPU and other shared
resources are given out by one small background process, the queue server: the first job that needs it starts it, it ends
by itself when nobody does, and there is nothing to install or watch. When memex is installed, the same hook runs memex's memory hooks and the MCP server passes memory tools through, so the
agent sees one set of tools. Layout and internals: [AGENTS.md](AGENTS.md).

## Good to know

Python 3.9 or newer, standard library only; macOS's built-in Python runs the hooks. Nothing leaves your computer:
loom makes no network calls (memory goes to your own memex server), and its queue server listens on this computer only and
answers nobody without the key in loom's own state folder.

Undo at any time with `python3 ~/.loom/install.py --remove`: it puts back what was there, and every file it changed
also has a dated backup next to it.
