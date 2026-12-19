# Other agents: handing work to Claude Code, Antigravity, Codex and the like

A session can belong to another coding agent instead of Icarus. It shows in the same list, is
followed, steered and stopped the same way, and goes on when the window closes.

    /agent antigravity fix the failing test in tests/test_gate.py     start one, on the open project
    Alt+S                                                             see what each is doing; Enter opens one
    Alt+B                                                             in its session: back to the chat it came from
    /land                                                             in its session: bring its work into your branch
    /lead backend add accounts, with sign-up and reset                give a whole feature to a lead, who splits it up
    /budget 2h, 500k tokens                                           what agents may use before you are asked; alone: what they did
    /team, Alt+G                                                      the team chat: what they say to each other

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
| `assign_lead` | gives a feature of several parts to a lead | likewise |
| `project_memory` | looks up what leads wrote down about the project | no |
| `workers` | says where they stand, or gives one's whole last reply | no |
| `message_worker` | tells one more, after what it is doing | no; refused in read only |
| `stop_worker` | stops one | no |
| `land_worker` | brings its work into your project | always, with the diff, in auto mode too |

He does not wait for them. When one finishes or fails, its report (cut to 800 characters) starts
a turn of his own and he tells you what came of it. Reports that arrive while he is answering wait
and come together. Agents you start with `/agent` are yours to follow: he is not told of those.

**One that waits for your approval** asks in the chat it was started from as well: the same card, with
its name, answered the same way (Alt+O opens its session). Only you can answer. Icarus is not woken
for it, and sees it only if he checks on his workers.

**Fewer questions**, for when several are at work:

- In auto mode, changes in its copy, harmless commands and reading public web pages go ahead.
- The card can allow **all of a kind** (`gate.py`'s `KINDS`: scripts written inside a command, commands
  that use the internet, ...): Alt+K from this agent, Alt+W from every agent of this chat, those started
  later too. Others that wait for the same go on at once. Nothing checks what an inline script does, so
  outside a sandbox allowing those is trusting the agent with them.
- When several wait for the same kind of thing, the card lists them and Alt+R allows all that are listed. Only
  what you can read there in full is listed; what always asks never is.
- DAEX's own worker has a sandbox on Linux and macOS, so scripts it writes into a command go ahead in auto
  mode, held to its copy ([below](#the-sandbox)).
- It lasts until the mode is switched to read only or asks first (in the chat, for the team).
- Agents follow the mode of the chat they were started from, unless you gave one its own in its
  session; give it the chat's mode and it follows again. One with its own mode also goes on when
  the chat is switched to read only.
- Deleting, installing, publishing, secrets, `ssh` or `gh`, and landing always ask. So does a web
  address on this machine or its network, or one that looks as if it carries something out.

**One that could not finish** says why: its replies were cut off, or it used all its steps. A reply
that is too long is tried again in smaller parts twice before that (`maxOutput` in
[config.md](config.md) is the most a reply may have).

`workers.chain` (6, ADR-0002's chain depth) is how many rounds of handing out and reading results
he may go through before you say something; 0 is no limit. Reports that wait are lost if the
Portal restarts; the agent's session keeps its answer.

## Leads: a feature of several parts

A lead stands between Icarus and the agents (ADR-0002). It gets a feature, looks at the code, hands the
parts to agents of its own, checks what comes back, hands out what is missing, and reports once, when all of
it is done. Icarus can appoint one (`assign_lead`), and so can you (`/lead name task`). It is named for
what it looks after, such as `backend` or `docs`.

- It changes nothing itself: it reads, searches the web and hands out. Its agents work as any do, each in
  its own copy, and you land each copy.
- In the sessions its agents stand under it. What they need to ask you shows in the chat, as for the others.
- It runs on `models.lead` (`null`: the main model) and may take `workers.maxTurns` steps at a time. A lead that is
  thinking does not count towards `workers.max`, or it could keep its own agents from starting.
- A lead starts no other lead. Leads of one chat can ask each other things; their agents ask within
  their own group, and their lead.

**What it remembers.** Each lead has a file in the project, `.daex/leads/<name>.json`, which git does not see:
what it wrote down (`remember`), and by itself what landed. A lead of the same name starts with the latest
of it in any later chat on the project, and Icarus can look things up in all of them. Each note names its files, and
says which have changed since. Finding a note costs no model turn. Delete the file to make a lead forget.

`workers.leads: false` turns them off. Tried once for real, with the local Qwen4 35B as Icarus, lead and
agent: a small feature, which it gave to one agent. Larger teams are only tested with scripted models.

## A budget

`workers.budget` (empty: none) is what the agents of one chat may use before you are asked, and `/budget` sets it
for the chat that is open, counted from that moment:

    /budget 2h        /budget 20 turns        /budget 500k tokens        /budget $5        /budget 2h, 500k tokens        /budget off

When it is used up a card asks whether they may go on: yes gives them as much again and wakes whoever
was held back, no means nothing new until you say something or set another budget. **What is running is
not cut off**, so one long turn can go over it; stop that one in its session. What you start yourself is never held back.
You are told at 80%, and the side panel shows what was used.

| Limit | What counts |
|---|---|
| time | an agent at work, without the time it waits for you. Two at once count twice |
| turns | one for each thing an agent, or a lead, was told to do |
| tokens | new input and output; what a provider read from its cache is left out. `daex` and leads always report it, Claude Code and Codex after each turn |
| cost | what the agent itself says, in dollars: Claude Code does. On a plan that is not what you pay |

`/budget` names the agents that report neither tokens nor cost: limit those by time or turns. Icarus's own
words are not counted, only what he hands out.

## The team chat

`/team` or Alt+G shows what was said on the open project: tasks given, questions, answers, results,
what waits for you, and Icarus's word on it, each message at most 800 characters. A name opens that session,
which holds everything else. Beside it, or in the top line of a narrow window, is who is on the project.
An agent goes by its session's title: a few words from Icarus or a lead when they hand out the task, else how the task
begins, until you rename it. The list beside the chat has its name under that, for `@name`.
Two with the same title go by their names.

What you type goes to Icarus, in this conversation. `@name` and your words go to that agent (Tab
completes the name); it takes them up after what it is doing. The answers come to the same place.

It is one chat per project folder: agents started from another conversation on it show too. It is the
record on the stream `project:<folder>` (`team.message` events), apart from the sessions' logs.

## Agents that ask each other

An agent can look at who else is at work, and send a short message to one of them, or to Icarus:

| Message | What happens |
|---|---|
| `ask` | it waits for the answer, up to `workers.wait` seconds. An answer that comes later starts a turn of its own |
| `note` | nobody is woken: the other reads it with the next thing it is told |

Only agents started from the same conversation, on the same project, reach each other. They cannot
hand out work, approve anything, or write to everybody. A question is put to the other as one from an
agent, not from you, with the request to change nothing for it. That is asked, not enforced: what it
does is still held to its own mode and your approvals.

It ends by itself (`workers` in the config):

- `chain` (6) counts these rounds as well as Icarus's.
- `messages` (20, over ten minutes, per conversation; ADR-0002's first guess, not a measurement) is how many
  they may send. At that they are refused, you are told once, and whatever you say next lets them
  go on. 0 is no limit. The same message twice is refused.
- `wait` (50 seconds) stays under the 60 that many agents give a tool. A slow model needs more, if
  its agent allows it.
- `talk: false` turns it off; agents started from then on are not given the tools.

`daex` has the two tools (`team`, `team_send`) built in. The others get them from a small MCP server,
`team_mcp.py`, named to them when their session starts, so any ACP agent that takes MCP servers can
use them. Tried with `daex`, Claude Code and Antigravity. Codex is given them too, but offers them to its
model in a form that llama.cpp drops, so they are not yet seen working there. An agent that refuses the server works without. Messages not yet read are lost if the Portal
restarts; the team chat keeps them.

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
"workers": {"max": 3, "prefer": "daex", "maxTurns": 50, "chain": 6, "copyMB": 1000,
            "talk": true, "messages": 20, "wait": 50, "sandbox": "auto", "budget": "", "leads": true}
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

The copy keeps its edits out of your checkout as long as it stays in its folder.

### The sandbox

**DAEX's own worker.** What goes ahead without asking you runs in a sandbox (`sandbox.py`), where the system
has one: [bubblewrap](https://github.com/containers/bubblewrap) on Linux, `sandbox-exec` on macOS, nothing yet on Windows.

- It can write only its copy (not `.git`) and a `/tmp` of its own. On Linux, what build tools write to their
  caches (`~/.cache`, `~/.cargo`, ...) goes to a layer that is thrown away.
- It has no network, unless you allowed "commands that use the internet" for it.
- Folders with keys and sign-ins (`~/.ssh`, `~/.aws`, browsers, DAEX's own, ...) are hidden. The rest of the disk can be read.
- **What you approve yourself runs outside it, as you saw it.** So does what a rule of yours allows.
- A command that needs more can ask for it (`outside`): the card says "outside its sandbox".
- The repository's git hooks do not run when DAEX commits its work: an agent can write those.

`workers.sandbox` is `auto` (use one if it works here), `off`, or `require` (do not start without one). DAEX
tries the sandbox before it relies on it. Where there is none, scripts in a command ask, as before.
Tested on Linux only. On macOS it is looser: a program can still ask the system's services for things.

**The others** run as their makers made them. Name the folders one keeps its own things in, and DAEX runs all of it
in the sandbox, with the network on: `"agents": {"mine": {"writes": ["~/.mine"]}}`. It is off until you do,
because a folder left out can cost you its sign-in. With the network on it can reach programs on this
machine, the Portal included. Otherwise use the agent's own settings or its sandbox, such as
`"command": ["agy", "acp", "--sandbox"]`.

Starting, directing and landing need the `approve` permission on a paired device.

## How it fits

    TUI, phone ── Portal ── acp_worker.py ── the agent (ACP over stdio) ── team_mcp.py ─┐
                        │         └─────── a local port, with a key ─────────────────┘
                        ├── agent_stdio.py --agent daex (your model, in a copy)
                        └── agent_stdio.py (Icarus)

`acp_worker.py` speaks the same events as `agent_stdio.py`, so clients need nothing new to follow
one. `worker.start` and `worker.land` ask; `worker.status` answers. Icarus's tools ask the Portal
(`portal/team.py`) with `portal.request` and get a `portal.reply`; `team.deliver` brings him
reports. Workers use the same two to speak with each other, and may ask for nothing else. Those three stay between the Portal and his process: a client may not send them. Each session's row keeps its
`agent`, `parent`, `role`, `worktree` and `branch`, for the team features of ADR-0002. `parent` makes them a
tree: a chat, its leads and workers, and a lead's workers. `worker.usage` tells the Portal what was used, and
`budget.set` is a client's.

## Not yet

- A budget for a whole project, over several chats; one that cuts off a turn under way.
- Other agents (Claude Code, Codex, ...) as leads: a lead is always DAEX's own harness, on any model.
- A sandbox on Windows.
