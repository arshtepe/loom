# Setting up loom (instructions for an LLM agent)

You are a Claude Code session asked to install loom on this machine. Read this whole file first, ask the questions in
section 1, then do sections 2 to 6 in order. Every step ends with a check you must actually run. Stop and tell the
user when a check fails; do not work around it.

If memex already runs on this machine with its own hooks (`~/.claude/settings.json` has commands under
`.memex/memex/hooks/`), stop here and follow [MIGRATION.md](MIGRATION.md) instead.

Ground rules:
- Never read a secret into the conversation. Loom needs none; memex's token stays in its own file.
- Merge into the user's Claude Code config, never replace it: `install.py` changes only its own entries, and backs up
  every file it touches (`<file>.bak-loom-<time>`).
- The repo lives at `~/.loom` (`%USERPROFILE%\.loom` on Windows). The hooks and the installed instructions use that path.
- Ask before installing any software, in one plain sentence.

## What you are installing

- One Claude Code hook for every event, `hook.py <Event>`: stops a tool call that would interrupt another session
  (same file, a branch switch, `git add -A` over their work), or that needs a resource another session holds; puts
  background jobs on a board; shows the board at session start; releases everything at session end.
- One MCP server per session, `mcp_server.py`, registered as `lessons`: `path_lock`, `checkout_status`,
  `status_set`, `sessions_active`, `resource_acquire`, `resource_release`, `resources_status`.
- A section in `CLAUDE.md` that tells sessions how to cooperate.
- State in `~/.loom/state/` (JSON files with a file lock each). No server, no Docker, no network.
- With memex (`~/.memex/memex`): the hook also runs memex's memory hooks and the MCP server forwards its memory
  tools, so sessions get one hook and one tool list for both.
- Optional: the same for OpenAI Codex (`~/.codex`) and GitHub Copilot (CLI, VS Code, JetBrains).

## 1. Ask the user first

Look before asking: which Claude Code config dirs exist (`~/.claude`, `~/.claude-*`), whether memex is installed
(`~/.memex/memex/hooks/manifest.json`), whether Codex (`~/.codex`) or Copilot (`~/.copilot`, a JetBrains or VS Code
Copilot config) is set up, and whether the machine has a GPU or a model server on the LAN that jobs share.

Then ask only these, in plain words, in one short message, one line each with the default in brackets, and wait:

> A few quick questions before I set up loom. Reply "defaults" to take what's in brackets.
>
> A. What name should the agents use for you in their messages? [your first name]
> B. I found <Codex / Copilot / neither>. Connect them too? [yes, the ones I found]
> C. Should jobs take turns on <the GPU / a model server / ...> so two heavy jobs never run at once? [yes, for what I found]
> D. Do you want a pool of spare copies of your main repos, so a new task can get its own checkout? Which repos? [no]

Everyday language only: no hooks, MCP, config dirs or file names in the questions.

## 2. Prerequisites

    python3 --version        # 3.9 or newer (macOS: the system python is fine)
    git --version

On Windows use `python` in place of `python3` everywhere below. Missing either: ask before installing it.

## 3. Get the repo

    git clone https://github.com/arshtepe/loom.git ~/.loom

Check: `ls ~/.loom/hook.py ~/.loom/install.py` both exist.

## 4. Configure

- Resources (answer C): `cp ~/.loom/config/resources.example.json ~/.loom/config/resources.json` and edit
  `resources`: one entry per shared thing, `capacity` (1 = one job at a time), `about`, and `commands` (regexes of
  shell commands that need it; the hook stops such a command while another session holds the resource). With answer
  C "no", leave the file out: the shipped example is used, and undeclared names still work as exclusive.
- Per-branch repos: only if the user works one branch per checkout in some repo, copy `config/policy.example.json`
  to `config/policy.json` and list it.
- Checkout pool (answer D): `cp ~/.loom/config/workspaces.example.json ~/.memex/workspaces/config.json` (create the
  folder) and replace the example repo with the user's repos: remote, default branch, existing checkouts for `pool`.

Check: `python3 ~/.loom/tools/resource.py status` lists the resources you configured.

## 5. Wire it in

    python3 ~/.loom/install.py --user-name "<answer A>"
    python3 ~/.loom/install.py --check

`--check` must show, for each config dir: `hooks loom 7`, `MCP lessons loom`, `CLAUDE.md loom section`. Without
memex it prints "coordination only, no memory": expected.

Answer B, for what was found:

    python3 ~/.loom/adapters/install_codex.py && python3 ~/.loom/adapters/install_codex.py --check
    python3 ~/.loom/adapters/install_copilot.py && python3 ~/.loom/adapters/install_copilot.py --check

Codex asks once to trust the new hooks (Settings > Hooks, or /hooks): tell the user.

## 6. Verify

Hook changes reach running sessions at once; the MCP server needs a new session. In a new session, check and cite:

1. The start block ends with "Other sessions on this machine" and "Pass your session id as `session`".
2. `sessions_active` answers; `status_set` with the session id answers "Status set".
3. Two sessions writing one file in a scratch git repo under `~` (not `/tmp`, which the hook skips): the second gets
   `BLOCKED`.
4. `cd ~/.loom && ./run_tests.sh` ends with `ALL PASSED` (Windows: `python -m unittest discover -s tests -t tests`).

## Report to the user

A few lines: what is connected (config dirs, Codex, Copilot), the resources set up, whether memex is in, the
`--check` output, and how to undo: `python3 ~/.loom/install.py --remove`.
