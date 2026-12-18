"""The team tools, as an MCP server: how an agent that is not DAEX's own speaks with the others.

    python team_mcp.py            (the agent starts it: acp_worker.py names it in session/new)

The Model Context Protocol over stdio, as far as two tools need it. It decides nothing: each call
goes to the acp_worker.py that runs this agent, over a local connection (DAEX_TEAM_PORT, proved by
DAEX_TEAM_KEY), which passes it to the Portal (portal/team.py) and brings back the answer.

TOOLS is also what DAEX's own worker offers its model (agent_stdio.py).
"""

import json
import os
import socket
import sys
import threading

NAME = "daex-team"
TOOLS = [
    {"name": "team",
     "description": "Who else works on this project, what each was given, and the messages left for you.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "team_send",
     "description": "Send a short message (800 characters at most) to one other agent on this project, or to icarus, who "
                    "handed out the work. kind ask: a question; you wait for the answer. kind note: something it should "
                    "know; it reads it later. Only for what you cannot find in the project yourself.",
     "inputSchema": {"type": "object", "properties": {
         "to": {"type": "string", "description": "its name, as team gives it, or icarus"},
         "kind": {"type": "string", "enum": ["ask", "note"]},
         "text": {"type": "string", "description": "all it needs to know to answer: it sees nothing of your work"}},
         "required": ["to", "kind", "text"]}},
]
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
out_lock = threading.Lock()


def send(**message) -> None:
    with out_lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        sys.stdout.flush()


def ask_worker(tool: str, args: dict) -> str:
    """One call, on a connection of its own: several can wait at once."""
    with socket.create_connection(("127.0.0.1", int(os.environ["DAEX_TEAM_PORT"])), timeout=10) as conn:
        conn.settimeout(None)  # an answer takes as long as workers.wait allows
        conn.sendall((json.dumps({"key": os.environ["DAEX_TEAM_KEY"], "tool": tool, "args": args}) + "\n").encode())
        with conn.makefile("r", encoding="utf-8") as reader:
            line = reader.readline()
    if not line:
        raise OSError("the connection closed")
    return str(json.loads(line)["text"])


def call(request_id, params: dict) -> None:
    name, args = params.get("name"), params.get("arguments")
    if name not in [t["name"] for t in TOOLS]:
        return send(id=request_id, error={"code": -32602, "message": f"no tool {name}"})
    try:
        text, failed = ask_worker(name, args if isinstance(args, dict) else {}), False
    except (OSError, ValueError, KeyError) as exc:
        text, failed = f"The team cannot be reached ({exc}). Go on without it.", True
    send(id=request_id, result={"content": [{"type": "text", "text": text}], "isError": failed})


def main() -> None:
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if not isinstance(m, dict) or "method" not in m or "id" not in m:
            continue  # a notification, or an answer: nothing here waits for either
        method, params = m["method"], m.get("params") if isinstance(m.get("params"), dict) else {}
        if method == "initialize":
            wanted = params.get("protocolVersion")
            send(id=m["id"], result={"protocolVersion": wanted if wanted in VERSIONS else VERSIONS[0],
                                     "capabilities": {"tools": {}}, "serverInfo": {"name": NAME, "version": "1"}})
        elif method == "ping":
            send(id=m["id"], result={})
        elif method == "tools/list":
            send(id=m["id"], result={"tools": TOOLS})
        elif method == "tools/call":
            threading.Thread(target=call, args=(m["id"], params), daemon=True).start()
        else:
            send(id=m["id"], error={"code": -32601, "message": f"no method {method}"})


if __name__ == "__main__":
    main()
