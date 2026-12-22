# Config, models and the `daex` command

## The `daex` command

One command for this machine, run from the checkout it lives in:

A first install, from a clone: `./install.sh` (or `.\install.ps1` on Windows PowerShell). It checks for Python 3.10+, `websockets` and
bun (and names the command for any that is missing: it installs nothing system-wide), puts
`daex` into `~/.local/bin`, then runs `daex update`. Flags pass through: `./install.sh --no-build`.

```sh
python3 daexcli.py install     # just the link: ~/.local/bin/daex → bin/daex
daex                           # the TUI, from any folder (daex --setup, daex ~/Projects/x ...)
daex ask "question"            # one answer in the terminal (daex.py)
daex update                    # pull upstream when safe, check, build, restart the Portal
daex doctor [--fix] [--live] [--tests]   # what is wrong, how to fix it; --tests runs the suites
daex config ...                # the config, its providers and keys (below)
daex status | restart          # the Portal
daex portal ...                # the Portal's own commands (python -m portal ...)
daex portal discord            # the Discord bot: set it up, say where it answers (docs/discord.md)
```

**`daex update`** brings the checkout up to its upstream branch when that is safe, and runs it:

1. asks upstream what is new, and fast-forwards to it, listing the commits it takes in; it
   does not pull over uncommitted changes, or when this branch has commits upstream lacks
   (it says so, and applies the checkout as it is). `--no-pull` skips asking.
2. migrates and validates the config
3. installs the TUI's packages if `package.json` or `bun.lock` changed
4. checks that the new code loads (every module the agent and the Portal run) and that the TUI
   builds (`--no-build` skips building)
5. installs the Portal's systemd user unit if there is none (`--no-unit` skips it)
6. waits until no answer is running and no approval is waiting (`--wait N`, default 120 s;
   `--force` cuts them short), then restarts the Portal, and checks that the new one reports
   the checkout's code hash

If the new code does not load, or the Portal does not come back on it, the checkout goes back
to the commit it was on (and the Portal restarts on that). If the Portal already runs this
code, it is left alone. A Portal started by hand or by the TUI is stopped and handed to the
unit. The test suites are not part of an update: `daex doctor --tests` runs them, and
`daex update --tests` runs them too, before restarting.

**`daex doctor`** checks the code and what it needs, the config (version, validity, file modes,
keys written in the clear), every model role (reachable, key accepted, model listed, a one-tool
test on local models), the embedder, the Portal (running, on this code, config applied, unit),
paired devices and Tailscale, and leftovers from older versions. It exits 1 if anything is wrong.
`--fix` does what is safe: migrate the config, make files private, move keys into
`secrets.json`, install the unit, restart a Portal on old code (when idle), remove the stale
agent copy. `--live` also asks hosted models one tiny question, which costs a few tokens.
`--tests` then runs both test suites (about 2 minutes), showing their progress as they go:
the agent's test by test, with its module and the time so far, the TUI's file by file, and
each failure the moment it happens.

## The config

`~/.config/daex/config.json`, version 2. The schema is `schema/v1/config.json`, the reader
`daexconfig.py` (Python) and `tui/src/config.ts` (TUI). A version 1 file (the flat one setup
wrote before) is read as version 2 and rewritten as it on the next save, or with
`daex config migrate`, which keeps `config.v1.json.bak`. Keys a program does not know are kept.

```json
{
  "version": 2,
  "you": "diizzy",
  "root": "/home/me/Projects/DAEX-Desk",
  "providers": {
    "local":     {"kind": "openai", "url": "http://127.0.0.1:8080/v1"},
    "embed":     {"kind": "openai", "url": "http://127.0.0.1:8090/v1"},
    "anthropic": {"kind": "anthropic", "key": "secret:anthropic"}
  },
  "models": {
    "main":   {"provider": "local", "model": "Qwen4-35B-A3B", "context": 0},
    "memory": {"provider": "anthropic", "model": "claude-haiku-5-5"},
    "embed":  {"provider": "embed"}
  },
  "agent":  {"budget": 0, "maxTurns": 15, "temperature": 0.7, "hands": ["read"], "compaction": "extractive"},
  "portal": {"port": 8795, "lendModel": "local", "localOnly": false},
  "tui":    {"look": {"scheme": "ash", "space": "share", "fall": 2, "boxes": "focus"}}
}
```

- **providers**: the servers. `kind` is `openai` (llama.cpp, Ollama, vLLM, LM Studio, OpenAI,
  OpenRouter, Groq: anything that speaks `/v1/chat/completions`) or `anthropic` (the Messages
  API, with prompt caching and thinking kept across tool calls). `url` is optional for
  `anthropic`; or `chatgpt` (a ChatGPT plan, signed in: below). `timeout` is how many seconds to wait for an answer (300). `headers` adds request headers (OpenRouter's `HTTP-Referer`, for one).
- **models**: which provider and model each role uses. `main` answers. `memory` writes the
  summaries when the history is compacted, and `worker` does the work Icarus hands to DAEX's own
  worker (`null` for either: the main model). `embed` gives recall its
  vectors (`null`: keyword search only). `context` (0: ask the server) and `maxOutput` are
  optional. `maxOutput` is the most tokens one reply may have, thinking included. Without it, that is an
  eighth of the context, between 4,096 and 16,384 (less where the context is under 16k), and no
  more than your model writes within 70% of `timeout`, by its measured speed. Claude gets
  32,000 if it is not set, and a ChatGPT plan sets its own.
- **agent**: `budget` is the history's token budget (0: sized from the model), `maxTurns` the
  steps per question, `orchestrate` whether Icarus leaves changes and commands to agents (`true`)
  or makes them himself too, `hands` what your model may do, as Icarus or as that worker (`read`, `write`, `run`; the last two ask first),
  `temperature` (not sent to Claude, which thinks), `compaction` (`extractive` or `model`).
- **agents**, **workers**: the other coding agents work can be handed to, and how many may work
  at once (`workers.max`, 0: no limit); `workers.chain` is how many rounds of work Icarus may
  hand out before you say something (0: no limit). `talk` (`true`) lets agents on one project ask each
  other things, `messages` how many times in ten minutes (0: no limit), `wait` how many seconds for an
  answer. `sandbox` (`auto`, `off`, `require`) holds DAEX's own worker to its copy, `budget` (`2h`, `500k tokens`, `$5`; empty:
  none) is what agents may use before you are asked, and `leads` lets Icarus give a feature to a lead, who runs on
  `models.lead`. None need an entry to start with: [agents.md](agents.md).
- **web**: how Icarus searches. `search` is `tavily` (hosted; `daex config key set tavily` keeps its
  key), `searxng` (your own server at `url`, with `json` among its `search.formats`) or `off`.
  Reading a page works without any of it. He opens only public addresses that you, a search, a
  file or a page showed him, and treats what they say as material, not as instructions.
- **portal**: its port (the model it lends is on the next one); `lendModel` says which main
  model paired devices may use: `local` (only one on this machine or network), `any` (a hosted
  one too, on your key and bill) or `off`; `localOnly` listens on this machine only.

The Portal checks the file every 2 seconds. When the model, limits or hands change, each
session's agent restarts with them after any turn it is running. Turn numbers carry on.

### In the TUI

`/settings` › config lists every setting by its dotted path, with a line on what the selected
one does. Enter changes one, `n` adds one (`models.memory = null`), `d` removes one. Each change
goes through `daex config set`, so the same checks apply: a value the Portal could not run with
is refused with the reason, and nothing is written. A key typed into a provider's `key` is
moved to `secrets.json`, and the config names it. The Portal applies a saved change within
seconds.

`/model` lists what every configured provider offers and switches to the one you choose, for the main
model, the worker (`/model worker …`) or leads (`/model lead …`). It runs these two, which other
programs can use too:

```sh
daex config models --json                                  # every provider's models, and each role's
daex config use anthropic claude-opus-5-5 --role lead --json   # only if the provider lists it
```

With `--json`, `use` asks the provider first and writes nothing unless it answers and has the model;
`use main --role worker --json` puts a role back on the main model. It changes the config, so every
session, and changing models restarts each session's agent after any turn it is running. What was said
is kept. A local server offers only what it lists: DAEX does not start or load models on it.

`/theme` writes `tui.look.scheme` and, for a colour of your own, `tui.look.accent` (`"#7fd4ff"`),
which takes the place of the scheme's. It restarts nothing.

### Your home folder as a project

It can be opened, after a question. He then reads everything in it without asking, so the places where
keys and sign-ins are usually kept (`sandbox.HIDDEN`: `~/.ssh`, browser profiles, DAEX's own folders and the
like) are closed to his file tools, left out of agents' copies, and hidden in the sandbox. This holds for any
project that has such a place in it. A key in a file elsewhere, such as a `.env`, can be read. Agents of other
makers have tools of their own: only the copy they work in is DAEX's doing. `daex portal projects` lists the
projects, and `daex portal projects remove NAME` takes one off, after which home asks again.

### Keys

A provider's `key` is a reference, never the key:

- `secret:NAME` reads `~/.config/daex/secrets.json` (mode 0600). `daex config key set NAME`
  asks for it without echoing it, and setup in the TUI writes it there. `daex config set
  providers.NAME.key VALUE` with a key, not a reference, moves it there too.
- `env:VAR` reads an environment variable. The Portal runs as a systemd unit, which does not
  see your shell's variables: `daex doctor` warns when a reference would come up empty there.

A key written straight into `config.json` still works; `daex doctor --fix` moves it.

### Hosted models

What you ask, and what the agent reads from your projects, are sent to the provider. The TUI
says so in setup, in settings and in the side panel, and `daex config show` marks each role
"this machine/network" or "hosted". Tool approvals work the same on any model.

```sh
daex config provider add anthropic --model claude-sonnet-5-5   # asks for the key; becomes main
daex config provider test anthropic --live                     # one tool call: a few tokens
daex config use local --role main                              # back to the local model
daex config use anthropic claude-haiku-5-5 --role memory       # summaries on a small model
daex config provider add openrouter                            # added, used by nothing yet
daex config set agent.maxTurns 20
daex config show                                               # keys shown as references only
```

Presets for `provider add`: `anthropic`, `chatgpt`, `gemini`, `openai`, `openrouter`, `groq`, `ollama`,
`llamacpp`, `lmstudio`. Any other name needs `--kind` and `--url`.

### Google Gemini (API key)

```sh
daex login gemini                      # saves your Gemini API key in secrets.json and adds the `gemini` provider
daex config use gemini gemini-2.5-pro  # run the main model on it
daex login gemini --status
daex logout gemini                     # removes the saved key from secrets.json
```

Or in the TUI: setup or `/settings` → "thinks with" → Gemini (`GEMINI_API_KEY` in the environment is also detected).

### A ChatGPT plan (Sign in with ChatGPT)

A ChatGPT Plus or Pro plan can run the agent with no API key: OpenAI offers its plan usage to
open-source apps run locally ([developers.openai.com/siwc](https://developers.openai.com/siwc/token-sharing-open-source)).
Usage counts against that plan and its limits; what is asked and read is sent to OpenAI.

```sh
daex login chatgpt                  # a browser signs in; the provider `chatgpt` is added
daex config use chatgpt gpt-6.2-sol # run the main model on it (daex login lists the plan's models)
daex login chatgpt --status
daex logout chatgpt                 # revokes the sign-in at OpenAI
```

Or in the TUI: setup or `/settings` → "thinks with" → ChatGPT plan.

- The first sign-in registers DAEX with OpenAI and keeps the client id it is given
  (`oaiapp_…`), with a random id for this machine. Both, and the tokens, are kept in
  `~/.config/daex/chatgpt-auth.json` and `chatgpt-host.json` (0600). Signing out keeps the
  registration, as OpenAI asks.
- The browser signs in at auth.openai.com and comes back to `127.0.0.1:1455` (another port if
  that one is taken). Over SSH the browser is on another machine: forward the port first
  (`ssh -L 1455:127.0.0.1:1455 HOST`), then open the address `daex login chatgpt` prints.
- Access tokens last an hour and are refreshed as needed; each refresh replaces the refresh
  token, one process at a time. If the sign-in ends (30 days unused, revoked, signed out),
  the agent says so, and `daex login chatgpt` signs in again.
- It speaks the Responses API, streamed and not stored, as the plan requires; it sends no
  temperature or output limit, which the plan refuses. The Portal never lends this model to
  paired devices: the plan is yours alone.
