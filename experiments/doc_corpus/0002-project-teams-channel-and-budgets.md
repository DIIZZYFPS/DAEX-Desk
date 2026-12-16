---
status: proposed
date: 2026-11-25
revised: 2026-11-26
deciders: Damarrion Morgan-Harper (DIIZZY)
scope: projects, features, leads, workers, channels, budgets, knowledge queries, lifecycle
parent: 0001-federated-daex-cluster-architecture.md
---

# ADR-0002: Project teams, channels and budgets

ADR-0001 sets the topology: Icarus, then a project lead, then feature leads, then workers. This ADR defines how they work together: what each layer does, how they talk without burning tokens, how budgets stop runaway loops, how past work is retrieved, and when things end. It replaces the original draft's rule that workers never talk directly.

## Context

Today (from the audit) delegation is one-shot. `claude_runner.py` runs Claude headless in `ask` or `edit` mode, with edits in a fresh git worktree on a `claude/<task_id>` branch that is landed by rebase and fast-forward, or held for review if it would conflict. `subagent_manager.py` caps persistent subagents (`MAX_PERSISTENT_SUBAGENTS`, default 3) and expires grants (`SUBAGENT_DEFAULT_TTL_HOURS`, default 168). `delegation.py` returns only a short `CompletionEnvelope` (summary capped at 1500 characters, errors at 500), so raw tool output never reaches the orchestrator. `subagent_resume.py` pauses a task for an operator decision. `supervision.py` repairs or redirects failing tool calls. A task cannot be revisited, so each new session re-reads the workspace and burns tokens.

The operator wants teams that stay warm for a feature, whose members can talk like a team chat with little chatter, and specialists who keep what they learned. One specialist cannot direct a whole project, because a project spans many domains. Three constraints shape the design:

- **A message is not free.** An agent only "hears" something when its model runs, so every delivered message costs a turn of the receiver.
- **The local model has one slot** on the operator's machine and is shared with voice. A moderator that spends a model turn on every message would queue behind the concierge.
- **Subscription CLIs report no per-token cost,** so a budget cannot be only in tokens or money.

Hermes offers patterns worth borrowing. Its `bot_loop_guard` is a sliding-window budget on bot-authored messages with a cooldown once the limit is hit. Its hosted-room discussion policy is a pure function: a fixed roster plus the typed log yields at most one next driver task, so a restart rebuilds state from the log. Its kanban decomposer fans a request into a small graph of child tasks whose parent wakes when they finish.

## Decision drivers

- Team collaboration with bounded token burn.
- Each specialist's work is contained, so its context stays focused.
- A cheap moderator that does not depend on the local model slot.
- Past work can be retrieved without reloading it into someone else's context.
- Any provider CLI can take part, so the mechanism must be provider-neutral.
- A runaway loop must pause, not spin, and must reach the operator.

## Decisions

### 1. Layers

| Layer | Owns | Lifetime | May spawn |
|---|---|---|---|
| **Icarus** (concierge) | Routing across projects | Permanent | Project leads |
| **Project lead** | Scope, splitting work into features, assigning feature leads, conflicts between features, project memory | The project | Feature leads |
| **Feature lead** (resident specialist) | Direction within its domain, its team, result quality, its own memory | Resident on the project | Workers |
| **Worker** | One job: research, design, implement, test, review or docs | The task | Nothing |

- **Only named personas can spawn. Workers never do.** The tree cannot grow without limit.
- **Depth is a ceiling, not a requirement.** A feature lead may do small work itself. A project lead may send a small fix straight to one worker.
- **A lead is not a running session.** Its model runs only at decision points (Decision 5). Between them it exists as stored state.
- **One resident lead per persona per project.** Several features assigned to the same lead each have their own working context and fold into the same lead memory. The same persona on another project is a separate instance with separate memory.
- A **project** is any directory or source (ADR-0001). A **feature** is the unit of work, whether or not the project is a repository.
- A **worker** is one provider session with a role tag, a runner, a capability grant and a callsign `{PERSONA}.{nn}`.

Project-local data lives in `<project>/.daex/`: `handoff/<feature>/` for artifacts, `worktrees/`, `notes/` and lead manifests. For repositories, the runtime adds `.daex/` to `.git/info/exclude`, not to the tracked `.gitignore`, so the project's own files are not changed.

### 2. Project types

A project has a type, detected when it is created and overridable by the operator. The type gates which personas may be its project lead (persona draft) and which safety backend it gets (Decision 9).

| Type | Detected as |
|---|---|
| `repo` | A single git-tracked root |
| `directory` | A directory or source that is not git-tracked |
| `federated` | More than one root or repository treated as one project (proposed third type, to confirm) |

### 3. The runner protocol

Each provider sits behind one `ExecutorRunner` interface: `start(task)`, `resume(session_id, input)`, `cancel`, `status` and `usage`. A runner declares whether it is `warm`, meaning its sessions can be resumed. For a runner that cannot resume, "warm" degrades to a cold start seeded with a handoff summary. Runners: the Claude CLI (generalising `claude_runner.py`), Google's CLI, the Codex CLI, direct APIs, and the local model for cheap work. The routing policy and cost mode in the profile choose the runner.

### 4. Channels and messages

There are two kinds of channel:

- A **feature channel** for a feature lead and its workers.
- A **project channel** for the project lead and its feature leads.

There is no chat between features' workers. Agents use channels through an **MCP server** with a small tool set: `team_send(to, kind, text, artifact?)`, `team_inbox()`, `handoff(to, artifact, note)` and `ask_lead(persona, question)`. Every provider CLI speaks MCP. Because budgets are enforced inside these tools, an agent cannot bypass them.

| Kind | Meaning | Wakes the receiver? |
|---|---|---|
| `note` | Information, no reply expected | No. Waits in the inbox. |
| `ask` | A question for one named recipient | Yes |
| `reply` | Answer to an `ask` | Yes, if the asker is waiting |
| `handoff` | An artifact plus what should continue | Yes |
| `blocked` | The sender cannot continue | Yes, to its lead |
| `done` | The sender finished | Yes, to its lead |

**Lead-to-lead asks.** A feature lead may ask another lead on the same project a question directly, for example whether something it needs already exists. This is an `ask` and a `reply` only. It cannot delegate work or assign tasks. Work is assigned only by the project lead. These asks count against the project budget.

Rules that keep chatter down:

- **Inbox, not interrupt.** An agent reads pending messages at the start of its next turn. A `note` never starts a turn by itself.
- **Every message names a recipient.** Only a lead may broadcast to its own team.
- **Messages are short** (a character cap, initially 800). Bulky content goes into an artifact file and the message carries its path.
- **Workers talk directly by default.** A per-project setting `channel.mode: routed` sends worker messages through the feature lead, as a fallback if a team proves noisy.
- **Lead chatter is a question or an update.** Leads do not hold open-ended discussions.

### 5. Moderation is deterministic

Channels are moderated by a **pure policy function** over the typed log. It decides who may speak next, whether a budget is exceeded and whether a chain should end. It makes no model call, so it does not queue on the local slot, and its state is rebuilt from the log after a restart. A lead's *model* runs only:

- when it is assigned work (to plan and decompose),
- at a handoff that needs judgement,
- when asked a question that the manifest cannot answer,
- when a budget is breached,
- when a feature completes (to fold it),
- and when the operator speaks to it.

### 6. Budgets and the circuit breaker

"Hop count" means agent-to-agent messages. Limits apply to every channel:

- **Chain depth.** The length of the causal chain of agent messages since the last operator input or lead decision, **counted across both channel kinds**, so a loop cannot hide by moving between layers.
- **Window rate.** A sliding-window message budget with a cooldown.
- **Feature cap.** A ceiling on messages and turns for a feature.
- **Project cap.** Feature budgets draw from the project's budget, so adding features cannot multiply spend without limit.

A repeated near-identical message (matched by a hash of normalised text) counts as a loop and trips the breaker immediately. Budgets are measured in **turns and wall-clock time** for subscription runners, and also in tokens or cost where a runner reports them. `economy` cost mode tightens them.

Initial defaults are placeholders to be tuned from real use: chain depth 6, 20 messages per 10 minutes per channel with a 5-minute cooldown, 100 messages per feature. The project cap has no default yet. All are in profile config, not code.

When a limit trips, the channel **pauses, it does not kill**. The lead summarises the state in one message and an approval request goes through the Portal (ADR-0003) offering to extend the budget by a stated amount, redirect, or stop. A `budget.exceeded` event is emitted.

### 7. Manifests, folding and asking a specialist

A dormant lead has no live memory. What it "knows" is what it has stored, so storage quality matters most.

Each feature lead keeps a **manifest** of what it built or learned: files or components, decisions and their reasons, and the **commit** each entry was true at (or file content hashes for non-git work). When a feature ends the lead **folds** it: it writes the summary, the lasting decisions and lessons, and the manifest entries into its own memory, from which they are retrieved later. Full logs stay on disk.

Knowledge is looked up in order of cost:

| Tier | Used for | Cost |
|---|---|---|
| 1. Manifest lookup | "Does X exist, and where?" | No model turn |
| 2. Ask the lead | "Why does it work this way?" or "Can I reuse it for this?" | One model turn |
| 3. Worker search | No lead owns it, or the answer is stale | Most expensive |

This is a form of retrieval through a specialist. Its guards:

- **Freshness without a model.** Before an answer is used, the runtime checks whether the cited files changed since the recorded commit or hash. If so, the lead rechecks them or marks the answer stale.
- **Sources required.** Answers cite files and commits. "I don't know" is a valid answer.
- **No lead is created just to answer.** If no lead on the project owns the topic, manifests are checked and then a worker searches.
- **Queries stay within one project.** Lead memory does not cross projects.

Whether this beats plain search on total tokens is unproven and is to be measured. The expected gains are a smaller context for the asker and access to the reasons behind decisions.

### 8. Handoffs and the blackboard

Substantial output goes to files under `.daex/handoff/<feature>/`, not into messages. A `handoff` message carries the path, a content hash and a short summary. Before dispatching the next step the lead checks that the file exists, is within the size limit and is inside the feature's directory. Workers may write only inside their own workspace and the feature's handoff directory.

A feature lead reports upward with capped envelopes (summary up to 1500 characters, the existing limit), never raw worker logs. This keeps each layer's context small.

### 9. Isolation by project type

- **`repo` and `federated`:** each write-capable worker gets its own git worktree on a feature branch, reusing the landing rules in `claude_runner.py` (rebase onto the checked-out branch and fast-forward, or hold for review on conflict or failing tests). At most one writer per worktree. Read-only roles use the main checkout read-only.
- **`directory`:** there is no version control to undo with. At most one writer per directory at a time, and the runtime takes a checkpoint of the files about to change before a writer runs. Deletes and overwrites are gated.
- The project lead serialises writers that would touch the same files.

Any rewrite of commit messages happens **before** anything is pushed. Rewriting pushed history is destructive and is gated.

### 10. Safety inside a team

Agents act under the project's capability grant and the approvals policy (ADR-0004). **No agent can approve on the operator's behalf.** A gate raised by any layer goes to the operator or the operator's allowlist, and a lead's agreement is not approval. Destructive or outward actions (push, merge, delete, deploy, spend beyond budget) need approval. Workers never hold push credentials. The privileged process performs the push after approval. Provider CLIs authenticate with their own logins.

### 11. Concurrency and decomposition

The project lead splits a request into features, and each feature lead splits its feature into a small task graph with roles and dependencies. Fan-out is limited. Initial defaults to tune: at most 3 concurrent workers per project, as the existing cap, with a smaller profile-wide ceiling under memory pressure. A respawn circuit breaker stops a worker that keeps crashing.

### 12. Lifecycle

| | Ends when | What survives |
|---|---|---|
| **Worker** | Its work is done, or a limit below is reached | Its report and handoff files |
| **Feature** | Merged, finished or abandoned | A fold in its lead's memory |
| **Feature lead** | Never by default. It goes dormant and stays on the project. The operator may dismiss it. | Everything it has folded |
| **Project lead** | The project is archived | Project memory |

Only spawned workers are killed in normal operation.

Worker states: `starting`, `working`, `waiting`, `idle` (warm), `paused` (awaiting approval), `cold` (session id kept, not warm), `retired`, `failed`. Lead states: `active`, `dormant`.

- **Idle timeout:** an idle worker goes `cold` (initial default 2 hours). Its session id is kept so a resume is still attempted.
- **Hard limit:** a worker is retired after a maximum age (initial default 168 hours).
- **Feature end:** on merge, or on the operator saying it is done, the lead folds the feature, retires its workers, removes worktrees after landing (the branch is kept) and archives the channel log.
- **Abandoned feature:** if the operator kills it, or it is idle beyond a timeout, the lead asks first, then folds what is worth keeping and retires.
- **Provider session lost:** the worker becomes `failed`, and its role restarts cold, seeded with the latest handoff artifacts and a digest of the channel log.
- **Long-open pull request:** workers go `cold` and are resumed when a review comment arrives, warm if possible.
- **Startup reconciliation:** on start the runtime scans the registry, marks workers whose processes are gone as `failed`, and applies restart policy through the respawn breaker.

### 13. Events

Team activity is published on the project stream (ADR-0003): `team.message` (channel, kind, from, to, text, optional artifact), `team.handoff`, `worker.status`, `lead.status`, `feature.status`, `feature.folded`, `budget.warning`, `budget.exceeded`, `gate.blocked`. Each carries the persona, callsign and designation of the actors.

## Options considered

- **No agent-to-agent messaging** (the original draft): rejected by the operator.
- **One specialist leading a whole project:** rejected, because a project spans many domains.
- **Mixed-persona worker teams** (a named persona joining another's team as a worker): rejected. Named personas are leads, and they ask each other questions instead.
- **Feature leads talking only through the project lead:** rejected. A direct question should not cost two relays.
- **Open group chat that every agent reads:** rejected, since cost grows with the square of team size and invites loops.
- **A model-driven moderator reading every message:** rejected as too slow on one shared local slot and expensive anywhere.
- **Retiring leads when a feature ends:** rejected, because their specialist memory is useful later.
- **Routed worker messages** (kept as `channel.mode: routed`).

## Consequences

Positive: bounded and visible chatter, focused context at every layer, specialist knowledge that persists, a moderator that costs no model turns, and only workers to clean up.

Negative and risks:
- An extra layer adds handoffs, and each is a model turn. If both lead layers run locally they share one slot.
- Lead answers can be stale or confidently wrong despite the guards.
- Fold quality decides how useful lead memory is, and a poor fold loses knowledge.
- Dormant leads accumulate memory that needs compaction and pruning.
- A `note` is seen only at the receiver's next turn.
- The default numbers are guesses until measured.

## Phase 3 slice

- The `ExecutorRunner` protocol with the Claude runner generalised, and one local-model runner.
- The channel MCP server (`team_send`, `team_inbox`, `handoff`, `ask_lead`) with typed messages and the inbox rule.
- Project lead, feature lead and worker layers, with only named personas spawning.
- Deterministic moderation, nested budgets and the pause-and-ask breaker.
- Manifests with commit or hash freshness checks, and folding.
- `.daex/`, handoff artifacts, worktrees for repositories and checkpoints for directories.
- Lifecycle states, feature-end retirement of workers and startup reconciliation.
- Events on the project stream.

Deferred: Gemini and Codex runners until their MCP injection is verified, `federated` projects, decomposition beyond a simple graph, and routed-mode tuning.

## Open questions

- **Provider support.** Checked against the installed CLIs on 2026-11-25 by reading `--help` only, without running any prompts. Resume is available on all four; per-session MCP injection is confirmed by flag only for Claude.

  | CLI (installed version) | Resume | Per-session MCP |
  |---|---|---|
  | `claude` 2.1.332 | `--resume <id>`, `--continue`, `-p` | `--mcp-config` with `--strict-mcp-config` |
  | `gemini` 0.69.0 | `--resume latest` or by index, `--session-id <uuid>`, `--session-file` | Servers are added with `gemini mcp add` (persistent); no per-session flag, only `--allowed-mcp-server-names` to filter |
  | `agy` 1.1.3 (Google's newer CLI; imports plugins from gemini and claude) | `--conversation <id>`, `--continue`, `-p` | None in `--help`; has a plugin system. Its changelog lists versions up to 1.5.18, so the install is probably behind |
  | `codex` 0.144.5 | `codex exec resume <id>` or `--last`, plus `fork` | `codex mcp add` (persistent); `-c key=value` overrides may allow inline config. Unverified |
  | `openai` | Not an agent CLI; it is the API SDK's command line, so it is an API runner only | n/a |

  To verify with a real spike: whether a persistent `daex-team` MCP entry can identify the calling agent (for example by an environment variable the runner sets, inherited by the server process), or whether a per-worker config file in the working directory is more reliable.
- **Federated type:** whether to keep it, and what it detects.
- **Fold format and lead memory compaction.**
- **Defaults:** all numeric defaults, including the project cap, need measurement.
- **Artifact format:** a light schema or free Markdown.
- **Lead models:** the local model by default (ADR-0001). Whether a very large project may opt into a cloud lead.
