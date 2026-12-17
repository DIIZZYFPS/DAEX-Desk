# DAEX-Desk

A small, provider-agnostic agent harness for a local OpenAI-compatible model.

- `harness.py`: the agent loop and `Memory`, which keeps the history under a token budget
  sized from the model (`size_budget`) and compacts it when full
- `memory_store.py`: the conversation store behind it (SQLite): every turn, notes and
  summaries, kept per conversation and shared by its sessions; recalled into each turn by
  keyword and, with the embedding server on `:8090`, vector search
- `daex.py`: chat with the agent from the terminal: `python daex.py --root <folder>`
- `tools.py`: the agent's tools, all confined to the project folder: reading (`list_dir`,
  `find_files`, `search`, `read_file`), and if setup gives them, changing files (`write_file`,
  `edit_file`) and running commands (`run_command`)
- `projects.py`: the projects a conversation can open (`~/.config/daex/projects.json`, and the
  setup's folder). A conversation starts with none open and talks about anything; the user
  (`/project` in the TUI, `project.open` from the phone) or the agent (`open_project`) opens one
- `gate.py`: execution gating: every change or command is shown as a diff or command and waits
  for an approval from the TUI or the phone, unless the policy in `~/.config/daex/approvals.json`
  allows or forbids it; `python -m portal approvals` lists who approved what
- `client.py`: client for the local server at `127.0.0.1:8080`
- `tui/`: the terminal interface (Bun and OpenTUI); see `tui/README.md`
- `portal/`: the agent as a service (ADR-0003) that the TUI and the phone connect to:
  `python -m portal serve`. Sessions several clients follow, an event log to catch up from,
  a local token for this machine and Tailscale device records for others; a device that
  asks to connect is shown in the TUI, which lets it in with a key. Paired devices can also use the
  desktop's model for their own harness (`portal/model.py`, on the next port). `python -m portal unit`
  prints a systemd user unit. How a client connects: [docs/portal.md](docs/portal.md)
- `agent_stdio.py`: one session's agent, run by the Portal; speaks the event protocol on stdin
  and stdout
- `events.py`, `schema/v1/events.json`: the event protocol (ADR-0003): envelope and event types
- `tests/`: `python3 -m unittest discover tests` runs the agent and the Portal against a fake
  model and checks every event against the schema

Needs Python 3.10 or newer and `websockets` (`jsonschema` for the tests); see `pyproject.toml`.
- `experiments/`: benchmarks for tool-output trimming, cache behaviour, reading long documents,
  retrieval, and memory across deep trims and sessions (`memory_bench.py`)

How tool output is trimmed, and why, is in [THESIS.md](THESIS.md).
