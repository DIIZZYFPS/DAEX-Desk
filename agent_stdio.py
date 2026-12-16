"""Serve the agent to one client over stdin and stdout, in the DAEX event protocol (ADR-0003).

    python agent_stdio.py --root <folder> [--endpoint URL] [--budget N] [--max-turns N]
                          [--memory FILE] [--session ID] [--conversation ID]

One JSON event per line each way; schema/v1/events.json defines them, events.py builds them.

In:   hello          first: the client's surface and caps (they choose the prompt fragment)
      message.user   a question; numbered and echoed back as message.user {turn, ref,
                     connection} at once, answered after the turns before it (turn rules)
      turn.control   {"action": "stop", "turn"?} stops that turn, or the running one, at once,
                     and forgets it as Ctrl-C does in daex.py; a queued turn is dropped.
                     Control events skip the queue. SIGINT stops the running turn too.
      session.new    forget the conversation
Out:  hello (the session is ready), status (thinking, tool, context), message.final, error,
      session.reset. A turn ends with message.final or an error that names it.

The Portal (portal/) runs one of these per session and relays its events; it can also be run
directly, as the tests do. Event ids here count per process; the Portal renumbers them from its
log so they survive restarts.
With --memory the conversation is saved there after each answer and loaded at start, so
closing the TUI does not end it. DAEX_AGENT_DIR, if set, is searched first for the agent's
modules, so a checkout of the TUI can run against another checkout's agent.
"""

import argparse
import json
import os
import queue
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, os.environ.get("DAEX_AGENT_DIR") or str(Path(__file__).resolve().parent))

# The protocol owns stdout. Anything else that prints goes to stderr, which the TUI drops.
OUT = sys.stdout
sys.stdout = sys.stderr
_write_lock = threading.Lock()


def write(event: dict) -> None:
    with _write_lock:
        OUT.write(json.dumps(event) + "\n")
        OUT.flush()


try:
    import client
    import events
    from daex import SYSTEM_PROMPT
    from harness import NOTES_HEADER, Agent, Memory, ToolCall
    from tools import read_only_tools
except Exception as exc:  # a missing or broken agent checkout: say so instead of a traceback
    # events.py may be what is missing, so this one envelope is written by hand.
    write({"v": 1, "id": 1, "ts": "", "stream": "session:none",
           "scope": {"conversation": "none", "visibility": "private"},
           "actor": {"kind": "system", "name": "core"}, "type": "error",
           "data": {"turn": None, "code": "fatal",
                    "message": f"cannot load the agent: {type(exc).__name__}: {exc}"}})
    sys.exit(1)


# For a surface that cannot show Markdown (the TUI's chat window): the reply is shown in full
# only while it is the latest, and to a ceiling, so brevity is asked for where the words are
# made, rather than only cut afterwards. Chosen once per session, so the prompt stays cached.
PLAIN_BRIEF = (
    " You are answering in a small chat window. Answer in at most three sentences, in plain "
    "prose, with no headings, tables or code blocks. Name the file and function instead of quoting "
    "code, and give a line number only if a tool result showed it to you. If there is more "
    "worth saying, say so in a few words and the user will ask."
)


def fragment(surface: str, caps: dict) -> str:
    """The per-surface part of the system prompt (ADR-0003, section 3)."""
    return "" if caps.get("markdown", True) else PLAIN_BRIEF


def phrase(call: ToolCall, args: dict) -> str:
    """The work line for a tool call, written here from its arguments rather than by the model."""
    path = str(args.get("path") or "").strip("./") or None
    if call.name == "read_file":
        return f"reading {path or 'a file'}" + (", further on" if args.get("offset") else "")
    if call.name == "list_dir":
        return f"looking in {path}" if path else "looking around the project"
    if call.name == "find_files":
        return f"finding {args.get('pattern', 'files')}" + (f" in {path}" if path else "")
    if call.name == "search":
        return f"searching for “{args.get('pattern', '')}”" + (f" in {path}" if path else "")
    if call.name == "save_note":
        return "noting that down"
    return call.name.replace("_", " ")


class Session:
    def __init__(self, args: argparse.Namespace, surface: str, caps: dict):
        self.args = args
        self.root = args.root.resolve()
        self.memory_file: Path | None = args.memory
        self.surface = surface
        self.system = SYSTEM_PROMPT.format(root=self.root) + fragment(surface, caps)
        self.stream = events.Stream(args.session or events.new_id("s"),
                                    args.conversation or events.new_id("c"))
        self.agent = self._make_agent()
        self.turn: int | None = None  # the client's number for the question being answered

    def emit(self, event_type: str, actor: dict = events.ICARUS, **data) -> None:
        write(self.stream.event(event_type, data, actor))

    def error(self, code: str, message: str, turn: int | None = None) -> None:
        self.emit(events.ERROR, events.SYSTEM, turn=turn, code=code, message=message)

    def _make_agent(self) -> Agent:
        def send(messages, tools):
            self.emit(events.STATUS, turn=self.turn, kind="thinking", text="thinking")
            reply = client.send_prompt(messages, tools=tools, temperature=self.args.temperature)
            memory = self.agent.memory
            tokens = reply.prompt_tokens + reply.completion_tokens
            self.emit(events.STATUS, turn=self.turn, kind="context",
                      text=f"{tokens} of {memory.max_tokens} tokens",
                      context={"tokens": tokens, "budget": memory.max_tokens,
                               "high": memory.high, "trims": memory.trims})
            return reply

        def on_tool(call: ToolCall, output: str) -> None:
            try:
                args = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            self.emit(events.STATUS, turn=self.turn, kind="tool",
                      text=phrase(call, args if isinstance(args, dict) else {}),
                      tool={"name": call.name, "args": call.arguments or "",
                            "output": output[:2000], "chars": len(output)})

        return Agent(
            send,
            tools=read_only_tools(self.root),
            max_turns=self.args.max_turns,
            system=self.system,
            memory=Memory(max_tokens=self.args.budget),
            on_tool=on_tool,
        )

    # ---- the conversation outlives the window ----
    def load(self) -> int:
        if not self.memory_file or not self.memory_file.exists():
            return 0
        try:
            saved = json.loads(self.memory_file.read_text())
            if saved.get("root") != str(self.root):
                return 0  # another project's conversation
            memory = self.agent.memory
            memory.messages = list(saved["messages"])
            memory.notes = list(saved.get("notes", []))
            memory.tokens_per_char = float(saved.get("tokens_per_char", memory.tokens_per_char))
            # Notes are pinned in one message; find it again so it is replaced, not repeated.
            memory._notes_message = next(
                (m for m in memory.messages
                 if m.get("role") == "user" and str(m.get("content", "")).startswith(NOTES_HEADER)),
                None,
            )
            if saved.get("conversation"):
                self.stream.conversation = str(saved["conversation"])
            return len(memory.messages)
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def save(self) -> None:
        if not self.memory_file:
            return
        memory = self.agent.memory
        data = {"root": str(self.root), "conversation": self.stream.conversation,
                "messages": memory.messages, "notes": memory.notes,
                "tokens_per_char": memory.tokens_per_char}
        try:
            self.memory_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = self.memory_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            tmp.chmod(0o600)
            tmp.replace(self.memory_file)
        except OSError as exc:
            print(f"could not save the conversation: {exc}", file=sys.stderr)

    def forget(self) -> None:
        self.agent = self._make_agent()
        self.stream.conversation = events.new_id("c")
        if self.memory_file:
            self.memory_file.unlink(missing_ok=True)
        self.emit(events.SESSION_RESET, events.SYSTEM, conversation=self.stream.conversation)

    def ask(self, turn: int, text: str) -> None:
        """Answer one question. On a stop or a server error the conversation is left as it was."""
        self.turn = turn
        saved = list(self.agent.memory.messages)
        try:
            result = self.agent.run(text)
        except KeyboardInterrupt:
            self.agent.memory.messages = saved
            self.error("stopped", "stopped; that question was forgotten", turn)
            return
        except ConnectionError as exc:
            self.agent.memory.messages = saved
            self.error("model", str(exc), turn)
            return
        except Exception as exc:  # a bug must not take the conversation down with it
            self.agent.memory.messages = saved
            self.error("internal", f"{type(exc).__name__}: {exc}", turn)
            return
        finally:
            self.turn = None
        self.save()
        self.emit(events.MESSAGE_FINAL, turn=turn, text=result.reply, done=result.done,
                  reason=result.reason, turns=result.turns)


class Inbox:
    """Reads stdin on its own thread, so control events reach the running turn at once.

    Questions are numbered and echoed here, as they arrive, so every follower of the session
    sees them in order even while an earlier turn is running.
    """

    def __init__(self):
        self.queue: "queue.Queue[dict | None]" = queue.Queue()
        self.session: Session | None = None
        self.busy = threading.Event()
        self.cancelled: set[int] = set()
        self._turns = 0
        self._lock = threading.Lock()
        self._main = threading.main_thread().ident
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                event = events.parse(line)
            except events.ProtocolError as exc:
                self._reject("protocol", str(exc))
                continue
            event["data"].pop("_turn", None)  # only the session numbers turns
            if event["type"] in events.CONTROL:
                self._control(event)
            else:
                self.queue.put(self.take(event))
        self.queue.put(None)  # the client has gone

    def take(self, event: dict) -> dict:
        """Number a question and echo it, once there is a session to number it in."""
        data = event["data"]
        if event["type"] != events.MESSAGE_USER or self.session is None or "_turn" in data:
            return event
        with self._lock:
            self._turns += 1
            data["_turn"] = self._turns
        self.session.emit(events.MESSAGE_USER, events.USER, turn=data["_turn"],
                          text=str(data.get("text", "")), ref=data.get("ref"),
                          connection=data.get("connection"))
        return event

    def _control(self, event: dict) -> None:
        data = event["data"]
        if event["type"] == events.TURN_CONTROL and data.get("action") == "stop":
            turn = data.get("turn")
            running = self.session.turn if self.session else None
            if self.busy.is_set() and (turn is None or turn == running):
                # Raises KeyboardInterrupt in the main thread, even inside a blocked request.
                signal.pthread_kill(self._main, signal.SIGINT)
            elif isinstance(turn, int):
                self.cancelled.add(turn)  # still queued: dropped when its time comes
            return
        what = data.get("action") if event["type"] == events.TURN_CONTROL else event["type"]
        self._reject("unsupported", f"{what} is not supported yet", data.get("turn"))

    def _reject(self, code: str, message: str, turn: int | None = None) -> None:
        if self.session:
            self.session.error(code, message, turn)
        else:  # before hello there is no session to number events for
            write(events.Stream("none", "none").event(
                events.ERROR, {"turn": turn, "code": code, "message": message}, events.SYSTEM))

    def get(self) -> dict | None:
        while True:
            try:
                return self.queue.get()
            except KeyboardInterrupt:
                continue  # a stop that arrived between questions has nothing to stop


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--endpoint", default=client.ENDPOINT)
    parser.add_argument("--budget", type=int, default=16_000)
    parser.add_argument("--max-turns", type=int, default=15)
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--memory", type=Path)
    parser.add_argument("--session", help="session id (the Portal chooses it)")
    parser.add_argument("--conversation", help="conversation id for a new conversation")
    args = parser.parse_args()

    signal.signal(signal.SIGINT, signal.default_int_handler)
    inbox = Inbox()
    if not args.root.is_dir():
        inbox._reject("fatal", f"{args.root} is not a folder")
        return 1
    client.ENDPOINT = args.endpoint.rstrip("/")

    # The session starts with the client's hello: its surface picks the prompt fragment.
    session = None
    while session is None:
        event = inbox.get()
        if event is None:
            return 0
        if event["type"] != events.HELLO:
            inbox._reject("protocol", f"send hello first, not {event['type']}")
            continue
        data = event["data"]
        session = Session(args, str(data.get("surface", "text")), dict(data.get("caps") or {}))
    inbox.session = session
    restored = session.load()
    session.emit(events.HELLO, events.SYSTEM, session=session.stream.session,
                 conversation=session.stream.conversation, surface=session.surface,
                 root=str(session.root), endpoint=client.ENDPOINT, budget=args.budget,
                 max_turns=args.max_turns, restored=restored)

    while True:
        event = inbox.get()
        if event is None:
            return 0  # the client has gone
        try:
            if event["type"] == events.MESSAGE_USER:
                data = inbox.take(event)["data"]  # numbered now if it came before the hello
                turn = int(data["_turn"])
                if turn in inbox.cancelled:
                    inbox.cancelled.discard(turn)
                    session.error("stopped", "stopped before it started", turn)
                    continue
                inbox.busy.set()
                try:
                    session.ask(turn, str(data.get("text", "")))
                finally:
                    inbox.busy.clear()
            elif event["type"] == events.SESSION_NEW:
                session.forget()
            elif event["type"] == events.HELLO:
                session.error("protocol", "this session has already started")
        except KeyboardInterrupt:  # a stop that landed between the answer and its event
            session.error("stopped", "stopped", session.turn)


if __name__ == "__main__":
    sys.exit(main())
