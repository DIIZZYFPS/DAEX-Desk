# DAEX-Desk

A small agent harness for any model: a local OpenAI-compatible server (llama.cpp, Ollama, vLLM,
LM Studio), a hosted one (OpenAI, Gemini, OpenRouter, Groq), Claude through Anthropic's own API, or a
ChatGPT plan signed in with `daex login chatgpt`.

```sh
./install.sh                 # Linux/macOS: checks what it needs, puts `daex` on your PATH, runs daex update
.\install.ps1                # Windows (PowerShell): same, writes %USERPROFILE%\.local\bin\daex.cmd
daex                         # the TUI: setup on the first run, then the chat
daex update                  # pull upstream when safe, check, build, restart the Portal
daex doctor --tests          # the test suites, with their progress
daex doctor                  # what is wrong, and how to fix it
```

The config (`~/.config/daex/config.json`: providers, which model does what, keys kept in
`secrets.json`) and the `daex` command are in [docs/config.md](docs/config.md).

- `harness.py`: the agent loop and `Memory`, which keeps the history under a token budget
  sized from the model (`size_budget`) and compacts it when full
- `memory_store.py`: the conversation store behind it (SQLite): every turn, notes and
  summaries, kept per conversation and shared by its sessions; recalled into each turn by
  keyword and, with the embedding server on `:8090`, vector search
- `daex.py`: chat with the agent from the terminal: `python daex.py --root <folder>`
- `tools.py`: the agent's tools, all confined to the project folder: reading (`list_dir`,
  `find_files`, `search`, `read_file`), and if setup gives them, changing files (`write_file`,
  `edit_file`) and running commands (`run_command`). In a Portal session those last two are for
  the agents Icarus hands work to ([docs/agents.md](docs/agents.md)), `daex` being your own model
- `web.py`: his `web_search` (Tavily or SearXNG) and `web_read`
- `projects.py`: the projects a conversation can open (`~/.config/daex/projects.json`, and the
  setup's folder). A conversation starts with none open and talks about anything; the user
  (`/project` in the TUI, `project.open` from the phone) or the agent (`open_project`) opens one.
  From this machine, `/project <path>` opens any folder; the agent needs your approval for one not listed
- `gate.py`: execution gating: every change or command is shown as a diff or command and waits
  for an approval from the TUI or the phone, unless the policy in `~/.config/daex/approvals.json`
  allows or forbids it; `python -m portal approvals` lists who approved what. Each session has a
  mode, switched with Shift+Tab: read only, ask first (the default), or auto, where harmless
  changes and commands, and reading public web pages, go ahead and risky ones ask. An answer can allow
  all of a kind, for one agent or the whole team. Auto reads the command's text: a seat belt,
  not a sandbox
- `daexconfig.py`, `schema/v1/config.json`: the one config, read by everything (the TUI reads
  the same file); version 1 configs are migrated
- `providers.py`: the model clients: `openai` (any OpenAI-compatible server), `anthropic`
  (the Messages API, with prompt caching and thinking kept across tool calls) and `chatgpt`
  (a ChatGPT plan, on the Responses API), with retries,
  usage counting and errors that say what to fix
- `chatgpt_auth.py`: Sign in with ChatGPT (a plan's usage, no API key): the browser sign-in,
  and tokens kept fresh across the Portal's agents
- `daexcli.py`, `bin/daex`: the `daex` command (`update`, `doctor`, `config`, the TUI)
- `client.py`: the old single-endpoint client, kept for scripts; it uses `providers.py`
- `tui/`: the terminal interface (Bun and OpenTUI); see `tui/README.md`
- `sandbox.py`, `budget.py`, `leads.py`: what holds a worker to its copy, what agents may use, what leads
  remember of a project
- `portal/`: the agent as a service (ADR-0003) that the TUI and the phone connect to:
  `python -m portal serve`. Sessions several clients follow, an event log to catch up from,
  a local token for this machine and Tailscale device records for others; a device that
  asks to connect is shown in the TUI, which lets it in with a key. Paired devices can also use the
  desktop's model for their own harness (`portal/model.py`, on the next port). `daex update`
  installs it as a systemd user unit. It applies config changes as they are saved, restarting
  a session's agent between turns. How a client connects: [docs/portal.md](docs/portal.md)
  On Discord: `daex portal discord` ([docs/discord.md](docs/discord.md)), your own agent in your direct
  messages, and a read-only one that knows nothing of yours in the server channels you allow.
- `agent_stdio.py`: one session's agent, run by the Portal; speaks the event protocol on stdin
  and stdout
- `agents.py`, `acp_worker.py`, `team_mcp.py`, `worktree.py`: other coding agents (Antigravity, OpenCode, Claude
  Code, Codex, anything that speaks ACP) in sessions of their own, each in its own git worktree:
  `/agent name task` in the TUI, `/team` for what they say to each other. See [docs/agents.md](docs/agents.md)
- `events.py`, `schema/v1/events.json`: the event protocol (ADR-0003): envelope and event types
- `tests/`: `python3 -m unittest discover tests` runs the agent and the Portal against a fake
  model and checks every event against the schema

Needs Python 3.10 or newer and `websockets` (`jsonschema` for the tests); see `pyproject.toml`.
- `experiments/`: benchmarks for tool-output trimming, cache behaviour, reading long documents,
  retrieval, and memory across deep trims and sessions (`memory_bench.py`)

How tool output is trimmed, and why, is in [THESIS.md](THESIS.md).
