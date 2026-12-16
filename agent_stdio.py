"""Serve the agent to the TUI: one JSON object per line on stdin and stdout.

    python agent_stdio.py --root <folder> [--endpoint URL] [--budget N] [--max-turns N]
                          [--memory FILE]

In:   {"type": "ask", "id": 1, "text": "..."}     one question
      {"type": "new"}                              forget the conversation
      SIGINT                                       stop the current question and forget it,
                                                   as Ctrl-C does in daex.py
Out:  ready, infer, step, context, reply, error, stopped, reset, fatal (see `emit` calls).

With --memory the conversation is saved there after each answer and loaded at start, so
closing the TUI does not end it. DAEX_AGENT_DIR, if set, is searched first for the agent's
modules, so a checkout of the TUI can run against another checkout's agent.
"""

import argparse
import json
import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, os.environ.get("DAEX_AGENT_DIR") or str(Path(__file__).resolve().parent))

# The protocol owns stdout. Anything else that prints goes to stderr, which the TUI drops.
OUT = sys.stdout
sys.stdout = sys.stderr


def emit(kind: str, **fields) -> None:
    OUT.write(json.dumps({"type": kind, **fields}) + "\n")
    OUT.flush()


try:
    import client
    from daex import SYSTEM_PROMPT
    from harness import NOTES_HEADER, Agent, Memory, ToolCall
    from tools import read_only_tools
except Exception as exc:  # a missing or broken agent checkout: say so instead of a traceback
    emit("fatal", message=f"cannot load the agent: {type(exc).__name__}: {exc}")
    sys.exit(1)


# The chat window shows a reply in full only while it is the latest, and to a ceiling, so
# brevity is asked for here, where the words are made, rather than only cut afterwards.
BRIEF = (
    " You are answering in a small chat window. Answer in at most three sentences, in plain "
    "prose, with no headings, tables or code blocks. Name the file and function instead of quoting "
    "code, and give a line number only if a tool result showed it to you. If there is more "
    "worth saying, say so in a few words and the user will ask."
)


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
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.root = args.root.resolve()
        self.memory_file: Path | None = args.memory
        self.agent = self._make_agent()
        self.current = 0  # id of the question being answered

    def _make_agent(self) -> Agent:
        def send(messages, tools):
            emit("infer", id=self.current)
            reply = client.send_prompt(messages, tools=tools, temperature=self.args.temperature)
            memory = self.agent.memory
            emit("context", tokens=reply.prompt_tokens + reply.completion_tokens,
                 budget=memory.max_tokens, high=memory.high, trims=memory.trims)
            return reply

        def on_tool(call: ToolCall, output: str) -> None:
            try:
                args = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            emit("step", id=self.current, name=call.name, args=call.arguments,
                 phrase=phrase(call, args if isinstance(args, dict) else {}),
                 output=output[:2000], chars=len(output))

        return Agent(
            send,
            tools=read_only_tools(self.root),
            max_turns=self.args.max_turns,
            system=SYSTEM_PROMPT.format(root=self.root) + BRIEF,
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
            return len(memory.messages)
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def save(self) -> None:
        if not self.memory_file:
            return
        memory = self.agent.memory
        data = {"root": str(self.root), "messages": memory.messages, "notes": memory.notes,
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
        if self.memory_file:
            self.memory_file.unlink(missing_ok=True)
        emit("reset")

    def ask(self, qid: int, text: str) -> None:
        """Answer one question. On a stop or a server error the conversation is left as it was."""
        self.current = qid
        saved = list(self.agent.memory.messages)
        try:
            result = self.agent.run(text)
        except KeyboardInterrupt:
            self.agent.memory.messages = saved
            emit("stopped", id=qid)
            return
        except ConnectionError as exc:
            self.agent.memory.messages = saved
            emit("error", id=qid, message=str(exc))
            return
        except Exception as exc:  # a bug must not take the conversation down with it
            self.agent.memory.messages = saved
            emit("error", id=qid, message=f"{type(exc).__name__}: {exc}")
            return
        self.save()
        emit("reply", id=qid, text=result.reply, done=result.done, reason=result.reason,
             turns=result.turns)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--endpoint", default=client.ENDPOINT)
    parser.add_argument("--budget", type=int, default=16_000)
    parser.add_argument("--max-turns", type=int, default=15)
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--memory", type=Path)
    args = parser.parse_args()

    if not args.root.is_dir():
        emit("fatal", message=f"{args.root} is not a folder")
        return 1
    client.ENDPOINT = args.endpoint.rstrip("/")
    session = Session(args)
    restored = session.load()
    emit("ready", root=str(session.root), endpoint=client.ENDPOINT, budget=args.budget,
         max_turns=args.max_turns, restored=restored)

    # A stop that arrives between questions has nothing to stop.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    while True:
        try:
            line = sys.stdin.readline()
        except KeyboardInterrupt:
            continue
        if not line:
            return 0  # the TUI has gone
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            if msg.get("type") == "ask":
                session.ask(int(msg.get("id", 0)), str(msg.get("text", "")))
            elif msg.get("type") == "new":
                session.forget()
        except KeyboardInterrupt:
            emit("stopped", id=session.current)


if __name__ == "__main__":
    sys.exit(main())
