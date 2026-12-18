# Other agents: handing work to Claude Code, Antigravity, Codex and the like

A session can belong to another coding agent instead of Icarus. It shows in the same list, is
followed, steered and stopped the same way, and goes on when the window closes.

    /agent antigravity fix the failing test in tests/test_gate.py     start one, on the open project
    Alt+S                                                             see what each is doing; Enter opens one
    Alt+B                                                             in its session: back to the chat it came from
    /land                                                             in its session: bring its work into your branch

## Letting Icarus hand it out

Ask him for a change, or name who should do it ("have antigravity fix the failing test"). He does
not write files or run commands himself: he looks things up (files, memory, the web), hands the
work out and tells you what came of it. Work for nobody in particular goes to `workers.prefer`
(`daex`, your own model). If no agent can be started, he keeps the hands setup gave him.

`"agent": {"orchestrate": false}` gives him his own hands back beside the agents: worth it if your
model answers one request at a time and small changes should not wait for a second conversation.

| His tool | Does | Asks you |
|---|---|---|
| `delegate` | starts an agent on a task, in the open project | in "asks first" mode; refused in read only |
| `workers` | says where they stand, or gives one's whole last reply | no |
| `message_worker` | tells one more, after what it is doing | no; refused in read only |
| `stop_worker` | stops one | no |
| `land_worker` | brings its work into your project | always, with the diff, in auto mode too |

He does not wait for them. When one finishes or fails, its report (cut to 800 characters) starts
a turn of his own and he tells you what came of it. Reports that arrive while he is answering wait
and come together. Agents you start with `/agent` are yours to follow: he is not told of those.
One that waits for your approval shows as "needs you" in the sessions panel; only you can answer.

`workers.chain` (6, ADR-0002's chain depth) is how many rounds of handing out and reading results
he may go through before you say something; 0 is no limit. Reports that wait are lost if the
Portal restarts; the agent's session keeps its answer.

**The project channel.** Each task, follow-up and result is also logged as a short `team.message`
event on the stream `project:<folder>`, apart from the sessions' own logs. Nothing shows it yet:
it is there for the team chat.

## What can be run

`daex` is DAEX's own harness on your own model, whatever that is: local, hosted or a plan. It uses
`models.worker` (`null`: the main model), so a small model can talk and a large one work, or the
reverse. Every change and command it makes passes the session's mode and your rules. It may take
`workers.maxTurns` (50) steps for a task: a guess at a fair size, more than the 15 a question gets;
0 is no limit. Icarus and his workers may share one server: one that answers a single request at a
time makes them wait for each other. A provider's `timeout` (300 seconds) covers that wait.

The others are any program that speaks the [Agent Client Protocol](https://agentclientprotocol.com) v1 (ACP).
`agents.py` knows how to start these once they are installed and signed in:

| Name | Needs | Tried with DAEX (2026-12-18, Linux) |
|---|---|---|
| `daex` (`local`) | a model in the config, and changing files or running commands allowed in setup | yes: whole tasks, with a local Qwen4 35B |
| `antigravity` (`agy`) | `agy` 1.5 or newer | yes: whole tasks |
| `opencode` | `opencode` | starts; no task given yet |
| `claude` | `daex agent add claude`, and Claude Code signed in | yes: small tasks, asking first and read only |
| `codex` | `daex agent add codex`, and `codex login` | its adapter with a local model in place of OpenAI's: every mode. Not yet on a ChatGPT plan |
| `gemini` | `gemini`; Google no longer serves it to personal accounts: use `antigravity` | refused by Google |

**Setting one up.** Setup and `/settings` › "work goes to" list them: Space picks one, and installs
its adapter if it needs one. From a shell:

    daex agent list              which there are, and what each needs
    daex agent add claude        install an adapter (again: bring it to the version DAEX was tried with)
    daex agent check claude      start it and see that it is signed in; its model is asked nothing
    daex agent remove claude     take the adapter away; the agent and its sign-in stay

Claude Code and Codex do not speak ACP themselves: an adapter from npm does it for them, about 400 MB
each, as it carries a copy of the agent. It needs Node.js 22 or newer, and goes into a folder of
DAEX's own (`~/.local/share/daex/agents`), never among your global packages. Your own Claude Code
is used if it is 2.1.327 or newer. `daex update` brings adapters to the versions DAEX was tried with.

Signing in is yours to do, with the agent's own command. `daex agent check` opens a real session to
find out, as an agent can say "logged in" of a sign-in that has ended.

The others run unmodified, under their own sign-in and plan. DAEX does not read their credentials.

The config changes these and adds others ([config.md](config.md)):

```json
"agents": {
  "antigravity": {"model": "gemini-4-neon"},
  "mine": {"title": "Mine", "command": ["my-agent", "--acp"], "env": {"MY_KEY": "secret:my-key"}}
},
"workers": {"max": 3, "prefer": "daex", "maxTurns": 50, "chain": 6, "copyMB": 1000}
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

For `daex`, the session's mode (read only, asks first, auto) and your approval rules hold for every
change and command, and setup's "What may it do?" is the limit. For the others they decide what the agent
**asks leave for**. What it does not ask, DAEX cannot refuse: an agent whose own settings allow
everything (Antigravity's `toolPermission: always-proceed`, for one) acts in any mode. The
session says so when it happens. Some also let harmless commands through by rules of their own.

Claude Code and Codex start in modes where they judge for themselves what needs asking, so DAEX
sets theirs (`modes` in the config changes it):

| Here | Claude Code | Codex |
|---|---|---|
| read only | plan: its plan is the answer | read-only |
| asks first | default: asks before changes | read-only: asks before changes |
| auto | default: DAEX answers what is harmless, and asks you the rest | workspace-write: free in its copy, sandboxed, asks beyond it |

The copy keeps its edits out of your checkout as long as it stays
in its folder; it is not a sandbox. For a real limit, use the agent's own settings or its sandbox,
such as `"command": ["agy", "acp", "--sandbox"]`.

Starting, directing and landing need the `approve` permission on a paired device.

## How it fits

    TUI, phone ── Portal ── acp_worker.py ── the agent (ACP over stdio)
                        ├── agent_stdio.py --agent daex (your model, in a copy)
                        └── agent_stdio.py (Icarus)

`acp_worker.py` speaks the same events as `agent_stdio.py`, so clients need nothing new to follow
one. `worker.start` and `worker.land` ask; `worker.status` answers. Icarus's tools ask the Portal
(`portal/team.py`) with `portal.request` and get a `portal.reply`; `team.deliver` brings him
reports. Those three stay between the Portal and his process: a client may not send them. Each session's row keeps its
`agent`, `parent`, `role`, `worktree` and `branch`, for the team features of ADR-0002.

## Not yet

- Limits on messages and spending (ADR-0002) beyond `workers.max` and `workers.chain`.
- Agents talking to each other, and the team chat.
