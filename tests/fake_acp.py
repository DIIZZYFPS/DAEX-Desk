"""A scripted ACP agent for the tests. The words of a prompt say what it does:

    write FILE      edits it without asking        ask-write FILE   asks first
    run COMMAND     asks to run it (to the end)    slow             works until it is cancelled
    plan            offers a plan to carry out, and ends its turn if that is refused
    die             its process ends               recall           says how many prompts it has had
    ask TO TEXT     team_send, to the end          note TO TEXT     likewise; "team" uses that tool
    notes TO WORDS  a note of each word            fetch URL        asks to read a page
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

lock, waiting, cancelled = threading.Lock(), {}, threading.Event()
state = Path(os.environ["FAKE_STATE"])  # its sessions, kept as a real agent keeps them
cwd = mode = None
servers = []
number = 100


def send(**m):
    with lock:
        print(json.dumps({"jsonrpc": "2.0", **m}), flush=True)


def update(**u):
    send(method="session/update", params={"sessionId": "f1", "update": u})


def call(id_, kind, title, path=None, raw=None, status="in_progress", content=()):
    return {"toolCallId": id_, "kind": kind, "title": title, "status": status, "rawInput": raw or {},
            "locations": [{"path": str(path)}] if path else [], "content": list(content)}


def leave(tool) -> bool:
    global number
    number += 1
    done = waiting[number] = [threading.Event(), None]
    send(id=number, method="session/request_permission", params={"sessionId": "f1", "toolCall": tool, "options": [
        {"optionId": "y", "kind": "allow_once", "name": "Yes"}, {"optionId": "y2", "kind": "allow_once", "name": "Yes, and more"}, {"optionId": "a", "kind": "allow_always", "name": "Always"},
        {"optionId": "n", "kind": "reject_once", "name": "No"}]})
    done[0].wait(20)
    return (done[1] or {}).get("outcome", {}).get("optionId") == "y"


def team(tool, **args) -> str:
    """A call to the MCP server it was given, after asking leave for it as Claude Code does."""
    if not leave(call("team", "other", f"mcp__daex-team__{tool}", raw=args)):
        return "no leave"
    s = servers[0]
    server = subprocess.Popen([s["command"], *s["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                              env={**os.environ, **{e["name"]: e["value"] for e in s["env"]}})
    answer = {}
    for i, (method, params) in enumerate([("initialize", {"protocolVersion": "2025-06-18"}), ("tools/list", {}),
                                          ("tools/call", {"name": tool, "arguments": args})]):
        print(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}), file=server.stdin, flush=True)
        answer = json.loads(server.stdout.readline())["result"]
    server.stdin.close()
    server.wait(5)
    return answer["content"][0]["text"]


def prompt(id_, text):
    cancelled.clear()
    seen = json.loads(state.read_text()) if state.exists() else []
    state.write_text(json.dumps([*seen, text]))
    words = text.split("The task:\n")[-1].split("\n\n")[0].split()
    if "question from" in text:
        words = words[1:] if words[0] == "slowly" and not time.sleep(3) else words
    if "Left for you" in text:
        update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": text.split("by the user:]")[1]})
        words = []
    update(sessionUpdate="usage_update", used=500, size=2000)
    update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "Looking "})
    update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "first."})
    reply, i = "Finished [it](file:///x/y.py).", 0
    while i < len(words):
        word, rest = words[i], words[i + 1:]
        i += 1
        if word in ("write", "ask-write"):
            path = Path(cwd) / rest[0]
            diff = {"type": "diff", "path": str(path), "oldText": None, "newText": "made\n"}
            tool = call(f"c{i}", "edit", "Edit", path, content=[diff])
            update(sessionUpdate="tool_call", **{**tool, "content": []})
            ok = word == "write" or leave(tool)
            if ok:
                path.write_text("made\n")
            update(sessionUpdate="tool_call_update", toolCallId=f"c{i}", status="completed" if ok else "failed", content=[diff])
        elif word == "run":
            tool = call(f"c{i}", "execute", "a command", raw={"command": " ".join(rest)})
            update(sessionUpdate="tool_call", **tool)
            ok = leave(tool)
            update(sessionUpdate="tool_call_update", toolCallId=f"c{i}", status="completed" if ok else "failed")
            reply = "It ran." if ok else "It was not allowed."
            break
        elif word == "fetch":
            ok = leave(call(f"c{i}", "fetch", f"Fetch {rest[0]}", raw={"url": rest[0], "prompt": "what it says"}))
            reply = "Read it." if ok else "It was not allowed."
            break
        elif word == "slow":
            update(sessionUpdate="tool_call", **call("slow", "search", "a long search"))
            cancelled.wait(30)
            return send(id=id_, result={"stopReason": "cancelled"})
        elif word == "plan":
            if not leave(call(f"c{i}", "switch_mode", "Approve Plan", raw={"plan": "# Change one line"})):
                return send(id=id_, result={"stopReason": "cancelled"})
        elif word == "die":
            print("out of luck", file=sys.stderr, flush=True)
            os._exit(3)
        elif word in ("ask", "note"):
            reply = team("team_send", kind=word, to=rest[0], text=" ".join(rest[1:]))
            break
        elif word == "notes":  # one of each word that follows
            reply = "\n".join(team("team_send", kind="note", to=rest[0], text=t) for t in rest[1:])
            break
        elif word == "team":
            reply = team("team")
        elif word == "recall":
            reply = f"{len(seen) + 1} prompts in mode {mode}; env {os.environ.get('FAKE_KEY')}."
    update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": reply})
    update(sessionUpdate="usage_update", used=600, size=2000, cost={"amount": 0.5 * (len(seen) + 1), "currency": "USD"})
    send(id=id_, result={"stopReason": "end_turn", "usage": {"totalTokens": 1500, "inputTokens": 300, "outputTokens": 200, "cachedReadTokens": 1000}})


if "--broken" in sys.argv:
    sys.exit("please sign in first")
for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params", {})
    modes = {"currentModeId": "normal", "availableModes": [{"id": "normal", "name": "n"}, {"id": "look", "name": "l"}]}
    if method is None:
        waiting[m["id"]][1] = m.get("result")
        waiting[m["id"]][0].set()
    elif method == "initialize":
        print("a banner, which is not JSON", flush=True)
        send(id=m["id"], result={"protocolVersion": 1, "agentCapabilities": {"loadSession": True}})
    elif method == "session/new" and "--signed-out" in sys.argv:
        send(id=m["id"], error={"code": -32000, "message": "Authentication required"})
    elif method == "session/new":
        cwd, servers = params["cwd"], params["mcpServers"]
        send(id=m["id"], result={"sessionId": "f1", "modes": modes})
    elif method == "session/load":
        cwd, servers = params["cwd"], params["mcpServers"]
        update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "the past"})
        send(id=m["id"], result={"modes": modes})
    elif method == "session/set_mode":
        mode = params["modeId"]
        send(id=m["id"], result={})
    elif method == "session/prompt":
        threading.Thread(target=prompt, args=(m["id"], params["prompt"][0]["text"]), daemon=True).start()
    elif method == "session/cancel":
        cancelled.set()
    else:
        send(id=m["id"], error={"code": -32601, "message": "no"})
