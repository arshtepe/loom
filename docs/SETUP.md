# Setting up loom and memex (instructions for an LLM agent)

You are a Claude Code session asked to set up loom on this machine. Loom is the entry point coding agents talk to;
memex is the memory behind it. One setup does both: you ask the user memex's questions once (section 1), install
memex with those answers (section 3), then wire loom in on top (section 4). Read this whole file first. Every step
ends with a check you must actually run; stop and tell the user when one fails, do not work around it.

If memex already runs on this machine with its own hooks (`~/.claude/settings.json` has commands under
`.memex/memex/hooks/`), do not install anything twice: follow [MIGRATION.md](MIGRATION.md) instead.

Ground rules:
- Never read a secret into the conversation. Keys and tokens go into files the user fills or a tool writes; you only
  handle their paths.
- Merge into the user's Claude Code config, never replace it, and back each file up first. Loom's `install.py`
  changes only its own entries and backs up every file it touches (`<file>.bak-loom-<time>`).
- Ask before installing any software, in one plain sentence. Everything else (ports, models, tokens, scopes, config
  dirs, which agents to connect, which machine resources jobs take turns on) you decide yourself with the defaults.
- Loom lives at `~/.loom`, memex at `~/.memex/memex` (`%USERPROFILE%\...` on Windows).

## 1. Ask the user

Look first, so the questions can be short: which Claude Code config dirs exist, whether another computer of theirs
already runs memex (a host on the LAN answering on port 8765), whether a local model server runs (LM Studio, Ollama).

Then send this, adjusted to what you found, in one short message, and wait for the reply:

> Before I set up memory and coordination for your coding agents, a few quick questions. Reply "defaults" to take
> what's in brackets.
>
> A. Should this computer keep the memory, or connect to another computer that already has it? [this one keeps it]
> B. Start fresh, or bring memories over from another computer? [fresh]
> C. Memory works better when an AI picks the right notes for each message. Use one running on this computer
>    (private, needs a strong graphics card), a paid online one (a small cost per message), or none for now? [none for now]
> D. Should it also remember personal things (family, health, money, home), or only work and projects? [only work]
> E. Is there another computer of yours that should share the same memory? [no]
> F. Can I look through your past Claude chats on this computer for times you corrected Claude, and suggest notes
>    from them? You approve each one. [yes, last 30 days]
> G. What name should Claude use for you? [your first name]
> H. Back up the memory every day to a compressed file on this computer, outside Docker, so it survives if Docker
>    breaks? [yes, keep 14 days in ~/.memex/backups]

Keep these answers: section 3 hands all of them to memex's setup, and G is also loom's `--user-name`. Ask a follow-up
only when an answer needs one (an address, a model, an old computer to copy from), again in one short message.

## 2. Prerequisites

    python3 --version        # 3.9 or newer (macOS: the system python is fine; Windows: `python`)
    git --version

Memex's own prerequisites (Docker on a computer that keeps the memory) are checked in its setup. Missing anything:
ask before installing it.

## 3. Install memex with these answers

    git clone https://github.com/arshtepe/memex.git ~/.memex/memex

Read `~/.memex/memex/docs/SETUP.md` and follow it from its section 2 to the end, as its section 1 says for an install
started by loom: the user has already answered, so do not ask its questions again. Its letters are the same as here:
A is its decision 1 (and 9), B is 3, C is 4, D is 12, E is 10, F is 14, G is 6, H is 15. Its decision 8 (install loom)
is yes: you are doing it. Everything memex's setup asks you to decide yourself, decide the same way.

Check: memex's own final checks passed (its setup lists them), and `curl -s localhost:8765/health` answers
`{"ok": true}` on a computer that keeps the memory.

## 4. Get loom and wire it in

    git clone https://github.com/arshtepe/loom.git ~/.loom

Shared machine resources: if this computer has a GPU that heavy jobs use, or memex's setup configured a model server
(answer C), copy `~/.loom/config/resources.example.json` to `~/.loom/config/resources.json` and keep the entries that
exist here (`gpu`, `lan-llm` for the model server). Otherwise leave it: undeclared names still work one job at a time.

    python3 ~/.loom/install.py --user-name "<answer G>"
    python3 ~/.loom/install.py --check

`--check` must show, for every config dir memex wired: `hooks loom 7, memex direct 0`, `MCP lessons loom`,
`CLAUDE.md loom section`. Loom has now taken over memex's hook and MCP entries and runs memex's hooks itself.

Connect the other agents that are installed here, without asking (say so in the report):

    python3 ~/.loom/adapters/install_codex.py && python3 ~/.loom/adapters/install_codex.py --check      # ~/.codex exists
    python3 ~/.loom/adapters/install_copilot.py && python3 ~/.loom/adapters/install_copilot.py --check  # Copilot is set up
    python3 ~/.loom/adapters/install_antigravity.py && python3 ~/.loom/adapters/install_antigravity.py --check  # ~/.gemini/config exists

Codex asks once to trust the new hooks (Settings > Hooks, or /hooks): tell the user. Antigravity loads the plugin
in its next new conversation.

## 5. Verify

Hook changes reach running sessions at once; the MCP server needs a new session. In a new session, check and cite:

1. The start block has `# Memories from past sessions` and ends with "Pass your session id as `session`".
2. One tool list with both kinds: `lessons_recall` (memory) and `sessions_active` (loom) both answer.
3. Two sessions writing one file in a scratch git repo under `~` (not `/tmp`, which the hook skips): the second gets
   `BLOCKED`.
4. `cd ~/.loom && ./run_tests.sh` ends with `ALL PASSED` (Windows: `python -m unittest discover -s tests -t tests`).

## Report to the user

Memex's final report (its setup says what goes in it), then in a few lines: which agents loom connected, the
resources jobs take turns on, the `--check` output, and how to undo loom alone: `python3 ~/.loom/install.py --remove`
puts memex's own hooks back.
