# Other agents: handing work to Claude Code, Antigravity, Codex and the like

A session can belong to another coding agent instead of Icarus. It shows in the same list, is
followed, steered and stopped the same way, and goes on when the window closes.

    /agent antigravity fix the failing test in tests/test_gate.py     start one, on the open project
    Alt+S                                                             see what each is doing; Enter opens one
    /land                                                             in its session: bring its work into your branch

## What can be run

Any program that speaks the [Agent Client Protocol](https://agentclientprotocol.com) v1 (ACP).
`agents.py` knows how to start these once they are installed and signed in:

| Name | Needs | Tried with DAEX (2026-12-18, Linux) |
|---|---|---|
| `antigravity` (`agy`) | `agy` 1.5 or newer | yes: whole tasks |
| `opencode` | `opencode` | starts; no task given yet |
| `claude` | `npm i -g @agentclientprotocol/claude-agent-acp` (uses the Claude Code you have) | no |
| `codex` | `npm i -g @agentclientprotocol/codex-acp` | no |
| `gemini` | `gemini`; Google no longer serves it to personal accounts: use `antigravity` | refused by Google |

Each runs unmodified, under its own sign-in and plan. DAEX does not read its credentials.

The config changes these and adds others ([config.md](config.md)):

```json
"agents": {
  "antigravity": {"model": "gemini-4-neon"},
  "mine": {"title": "Mine", "command": ["my-agent", "--acp"], "env": {"MY_KEY": "secret:my-key"}}
},
"workers": {"max": 3, "copyMB": 1000}
```

`workers.max` is how many may work at once; 0 is no limit. 3 is ADR-0002's cautious start and
says nothing about your machine: agents on a plan or a large server may take far more.

## Its copy of the project

Each agent works in a git worktree, `<project>/.daex/worktrees/<name>`, on a branch `daex/<name>`
(`worktree.py`). `.daex/` is hidden from git through `.git/info/exclude`.

- It starts from your last commit. Uncommitted changes and ignored files (`node_modules`,
  `.env`) are not in it; starting one says how many changes it misses.
- What a turn changed is committed to that branch, under the agent's name.
- `/land` rebases the branch onto the one you have checked out and fast-forwards yours to it. A
  conflict, or uncommitted work of yours in the same files, stops it and leaves the branch.
- Deleting the session removes the copy. The branch stays if it has work that has not landed.

**A folder that is not under git**, or has no commit yet, gets a plain copy in the same place. It
has your files as they are now, without folders such as `node_modules` and `.venv`, and a private
git history to tell what changed. Your folder is not made a repository.

- `/land` copies back the files that changed. If you changed any of them meanwhile, nothing is
  copied and it says which.
- Files a `.gitignore` in the folder names are copied in, but do not land.
- Deleting the session keeps the copy if it has work that has not landed.
- `workers.copyMB` (1000) is the largest folder copied, so that opening a home folder does not
  copy all of it; 0 is no limit.

## What it may do

The session's mode (read only, asks first, auto) and your approval rules decide what the agent
**asks leave for**. What it does not ask, DAEX cannot refuse: an agent whose own settings allow
everything (Antigravity's `toolPermission: always-proceed`, for one) acts in any mode. The
session says so when it happens. The copy keeps its edits out of your checkout as long as it stays
in its folder; it is not a sandbox. For a real limit, use the agent's own settings or its sandbox,
such as `"command": ["agy", "acp", "--sandbox"]`.

Starting, directing and landing need the `approve` permission on a paired device.

## How it fits

    TUI, phone ── Portal ── acp_worker.py ── the agent (ACP over stdio)
                        └── agent_stdio.py (Icarus)

`acp_worker.py` speaks the same events as `agent_stdio.py`, so clients need nothing new to follow
one. `worker.start` and `worker.land` ask; `worker.status` answers. Each session's row keeps its
`agent`, `parent`, `role`, `worktree` and `branch`, for the team features of ADR-0002.

## Not yet

- Icarus cannot hand out work himself, and is not told when an agent finishes.
- The local model as a worker, agents talking to each other, and the team chat.
