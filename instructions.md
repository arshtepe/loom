## Other sessions, and not stepping on them

Several Claude sessions often work at once, sometimes in the same checkout. Session start prints your session
id and who else is active, where, and on what.

- Sessions cooperate. Working in the same checkout as another session is normal: one on the frontend and one
  on the backend, or different files in one folder. Only what would interrupt the other is stopped: editing a
  file they edited in the last few minutes, switching the branch (checkout, switch, rebase, reset, pull,
  merge, stash) while they work there, or `git add -A` / `commit -a` over their unfinished work. Stage your own
  files by path.
- Checkouts a repo's policy marks per branch (~/.loom/config/policy.json): if another session is
  working in one, join it with `path_lock(session, <checkout>, purpose)` only when your change belongs on that same
  branch. Otherwise use another checkout or a worktree.
- Need your own checkout (a new task on its own branch, or the one here is busy)? Do not switch someone
  else's. Where ~/.memex/workspaces/config.json exists, run `python3 ~/.loom/tools/workspace.py acquire
  --repo <repo> --branch <branch> --session <your id> --purpose "<task>"`: it hands you a free checkout (reusing an
  idle one, or cloning into ~/.memex/workspaces), reserves it, and prints the path to work in; `workspace.py release`
  when done. Otherwise use your agent's own worktree (Claude Code: EnterWorktree), or
  `git worktree add ../wt-<branch> <branch>`.
- Before a branch switch, rebase or pull, `checkout_status(path)` says whether anyone would be disrupted.
  `path_lock` is a shared claim ("I'm on services/llm for TICKET-12"); `exclusive=true` only when truly needed.
  Keep your line current with `status_set(session, "...")`.
- Machine resources that are not folders (the GPU for video generation or local inference, the LAN LLM box for
  batch jobs, a device) are shared too: `resource_acquire(session, "gpu", purpose)` before a job that saturates
  one, `resource_release` after. For a shell job, `python3 ~/.loom/tools/resource.py run gpu
  --session <id> --purpose "..." -- <command>` waits its turn, holds, renews and releases. Names and capacities
  are in ~/.loom/config/resources.json (resources.example.json until this machine has its own); an
  unlisted name works as exclusive.
- If a tool call comes back WAIT, BLOCKED or STOP, do not work around it and do not force it. Tell {user} who
  is there and what they are doing, and follow the options in the message.
