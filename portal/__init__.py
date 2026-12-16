"""The Portal (ADR-0003): the agent as a service that the TUI and the phone connect to.

    python -m portal serve              # what the systemd unit runs
    python -m portal devices add NODE   # let a Tailscale device connect
    python -m portal status

One process. Clients connect to /v1/stream (WebSocket) and speak the event protocol of
schema/v1/events.json. Each session's agent runs as its own worker process (agent_stdio.py);
several connections can follow one session; every event is logged, so a client that drops
catches up with `since`. Only localhost and the Tailscale addresses are listened on.

    config.py    where things live, settings, the local token, device records
    auth.py      who is connecting: a local token, or a Tailscale identity with a device record
    log.py       SQLite: sessions and the event log
    sessions.py  a session, its worker process and the connections following it
    server.py    the WebSocket and HTTP endpoints
"""

import sys
from pathlib import Path

# The agent's modules (events, harness, ...) live at the repository root, beside this package.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
