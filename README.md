# DAEX-Desk

A small, provider-agnostic agent harness for a local OpenAI-compatible model.

- `harness.py`: the agent loop and `Memory`, which keeps the history under a token budget
- `daex.py`: chat with the agent from the terminal: `python daex.py --root <folder>`
- `tools.py`: the read-only tools (`list_dir`, `find_files`, `search`, `read_file`), all confined
  to the project folder; and `run_command` (after approval), used only by the experiments until
  execution gating replaces it
- `client.py`: client for the local server at `127.0.0.1:8080`
- `experiments/`: benchmarks for tool-output trimming, cache behaviour, reading long documents and retrieval

How tool output is trimmed, and why, is in [THESIS.md](THESIS.md).
