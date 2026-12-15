# DAEX-Desk

A small, provider-agnostic agent harness for a local OpenAI-compatible model.

- `harness.py`: the agent loop and `Memory`, which keeps the history under a token budget
- `tools.py`: `read_file` (inside the project folder) and `run_command` (after approval)
- `test.py`: client for the local server at `127.0.0.1:8080`
- `experiments/`: benchmarks for tool-output trimming and cache behaviour

How tool output is trimmed, and why, is in [THESIS.md](THESIS.md).
