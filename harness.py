"""Barebones, provider-agnostic agent harness: LLM loop, tools, turn budget, memory."""

import json
from collections.abc import Callable
from dataclasses import dataclass

# OpenAI chat format: role, content, and for tool use tool_calls / tool_call_id.
Message = dict

SYSTEM_PROMPT = (
    "You are an agent working on a task. Use the tools when you need information "
    "or need to act. Old tool results get removed to save space, so as soon as you read "
    "a fact you will need later, record it with save_note. Never state a value you cannot "
    "see in a result, a note or one of your own earlier answers: read it again. Your "
    "earlier answers stay reliable after the tool calls behind them are removed. When the "
    "task is complete, reply with the answer and no tool call."
)
# Tool output kept when a result arrives: the start and the end, where errors and
# summaries usually are. Measured on the local model (experiments/bench.py): 1_500
# sent ~60% fewer prompt tokens than an 8_000 head-only cut, with no lost answers.
MAX_TOOL_OUTPUT_CHARS = 1_500
HEAD_SHARE = 2 / 3
STUB_CHARS = 200
STUB_AFTER_TURNS = 2  # results this many assistant turns old are shortened to a stub
# A paged tool (read_file) marks each page with this. Once the model asks for a later page
# of a file, that file's pages are not stubbed early: a model reading a document needs the
# earlier pages, and without them it re-reads the file until it runs out of turns
# (experiments/doc_read.py: 11/18 correct with stubbing, 18/18 without). A first page read
# only to look something up is stubbed like any other result.
PAGE_MARK = "[page: chars"
FINAL_ANSWER = (
    "You are out of tool calls. Answer now from what you have read. Say which parts you "
    "could not check instead of guessing them."
)
NOTES_SHARE = 0.2  # of the token budget
NOTES_HEADER = "Notes you saved earlier:"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON text, as the model wrote it


@dataclass
class Reply:
    content: str
    reasoning: str
    tool_calls: list[ToolCall]
    finish_reason: str  # "stop", "length" or "tool_calls"
    prompt_tokens: int
    completion_tokens: int


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema of the arguments
    run: Callable[..., str]
    paged: bool = False  # returns bounded pages marked with PAGE_MARK: not truncated

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


SendFn = Callable[[list[Message], list[dict]], Reply]  # messages, tool schemas in


class Memory:
    """In-process conversation history, kept under a token budget.

    Tool results are shortened to a stub once `stub_after` assistant turns have
    followed them: by then the model has used them or saved a note. Pages of a file the
    model is reading page by page are kept until a trim, since it still needs them. That only edits
    the last few turns, so the server recomputes little of the prompt. The rest of the
    history changes only when a request would pass `high` of the budget; it then
    shrinks to `low`.
    """

    def __init__(
        self,
        max_tokens: int = 16_000,
        high: float = 0.8,
        low: float = 0.5,
        stub_after: int | None = STUB_AFTER_TURNS,
    ):
        if max_tokens < 1:
            raise ValueError("max_tokens must be at least 1")
        self.max_tokens = max_tokens
        self.high = high
        self.low = low
        self.stub_after = stub_after
        self.messages: list[Message] = []
        self.tokens_per_char = 0.25  # guess until the server reports real usage
        self.trims = 0
        self.notes: list[str] = []
        self._notes_message: Message | None = None

    def save_note(self, note: str) -> str:
        size = sum(len(n) for n in [*self.notes, note]) * self.tokens_per_char
        if size > self.max_tokens * NOTES_SHARE:
            return "Error: notes are full, this one was not saved"
        self.notes.append(note)
        return "Saved."

    def _pin_notes(self, task: Message) -> None:
        """Put all notes in one message after the task, where trimming cannot remove them."""
        if not self.notes:
            return
        self.messages = [m for m in self.messages if m is not self._notes_message]
        self._notes_message = {
            "role": "user",
            "content": "\n".join([NOTES_HEADER, *(f"- {n}" for n in self.notes)]),
        }
        after_task = next(i for i, m in enumerate(self.messages) if m is task) + 1
        self.messages.insert(after_task, self._notes_message)

    def estimate(self, extra_chars: int) -> int:
        """Estimated prompt tokens; `extra_chars` covers the system prompt and tool schemas."""
        return int((extra_chars + _chars(self.messages)) * self.tokens_per_char)

    def calibrate(self, prompt_tokens: int, request_chars: int) -> None:
        if prompt_tokens > 0 and request_chars > 0:
            self.tokens_per_char = prompt_tokens / request_chars

    def _stub_used(self) -> None:
        """Shorten results that `stub_after` assistant turns have already followed."""
        if self.stub_after is None:
            return
        reading = self._files_being_read()
        seen = 0
        for message in reversed(self.messages):
            if message["role"] == "assistant":
                seen += 1
            elif message["role"] == "tool" and seen >= self.stub_after:
                if PAGE_MARK in message["content"] and message["tool_call_id"] in reading:
                    continue
                _stub(message)

    def _files_being_read(self) -> set[str]:
        """Ids of the page results of files the model has asked a later page of."""
        page_ids = {
            m["tool_call_id"] for m in self.messages
            if m["role"] == "tool" and PAGE_MARK in m["content"]
        }
        pages: dict[str, list[str]] = {}  # path -> ids of its page results
        paging: set[str] = set()
        for message in self.messages:
            for call in message.get("tool_calls") or []:
                if call["id"] not in page_ids:
                    continue
                try:
                    args = json.loads(call["function"]["arguments"] or "{}")
                    path, offset = str(args["path"]), args.get("offset") or 0
                except (json.JSONDecodeError, KeyError, TypeError):
                    continue
                pages.setdefault(path, []).append(call["id"])
                if isinstance(offset, int) and offset > 0:
                    paging.add(path)
        return {call_id for path in paging for call_id in pages[path]}

    def fit(self, task: Message, extra_chars: int) -> None:
        """Stub used results; if still too big, drop old turns, then cut new results.

        `task` is never touched.
        """
        self._stub_used()
        if self.estimate(extra_chars) <= self.max_tokens * self.high:
            return
        self.trims += 1
        # Notes are pinned only here: the prompt start changes now anyway.
        self._pin_notes(task)
        target = self.max_tokens * self.low

        # Results after the last assistant message have not been read by the model yet.
        last = max(
            (i for i, m in enumerate(self.messages) if m["role"] == "assistant"),
            default=0,
        )
        for message in self.messages[:last]:
            if self.estimate(extra_chars) <= target:
                break
            if message["role"] == "tool":
                _stub(message)

        # A group is one message, or an assistant message with its tool results.
        groups: list[list[Message]] = []
        for message in self.messages:
            if message["role"] == "tool" and groups:
                groups[-1].append(message)
            else:
                groups.append([message])
        # Tool work goes first: earlier questions and final answers are the compact record
        # of what was found, so they are dropped only when nothing else is left.
        for droppable in (_is_tool_work, lambda group: True):
            index = 0
            while index < len(groups) - 1 and self.estimate(extra_chars) > target:
                first = groups[index][0]
                if first is task or first is self._notes_message or not droppable(groups[index]):
                    index += 1
                    continue
                del groups[index]
                self.messages = [m for group in groups for m in group]

        self._cut_unread(extra_chars)

    def _cut_unread(self, extra_chars: int) -> None:
        """Share the remaining room between the results the model has not read yet."""
        if self.estimate(extra_chars) <= self.max_tokens * self.high:
            return
        unread: list[Message] = []
        for message in reversed(self.messages):
            if message["role"] != "tool":
                break
            unread.append(message)
        if not unread:
            return
        other_chars = extra_chars + _chars(self.messages) - sum(len(m["content"]) for m in unread)
        room = self.max_tokens * self.high / self.tokens_per_char - other_chars
        # Leave space for the notice added to each result and for JSON escaping.
        share = max(STUB_CHARS, int(room / len(unread) * 0.9) - STUB_CHARS)
        for message in unread:
            content = message["content"]
            if len(content) > share:
                message["content"] = (
                    f"{content[:share]}\n[cut here: only {share} of {len(content)} chars shown. "
                    "You have not seen the rest. Do not guess it; read it again in smaller "
                    "parts if you need it.]"
                )


def _is_tool_work(group: list[Message]) -> bool:
    return group[0]["role"] == "assistant" and bool(group[0].get("tool_calls"))


STUB_MARK = "[rest removed:"


def _stub(message: Message) -> None:
    content = message["content"]
    if len(content) > STUB_CHARS * 2 and STUB_MARK not in content:
        message["content"] = (
            f"{content[:STUB_CHARS]}\n{STUB_MARK} {len(content)} chars originally. "
            "Do not guess it; run the tool again.]"
        )


def truncate(output: str, tool: "Tool", args: dict, cap: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """Keep the start and the end of `output`, saying exactly how to read the middle."""
    if len(output) <= cap:
        return output
    head = output[: int(cap * HEAD_SHARE)]
    tail = output[len(output) - (cap - len(head)) :]
    if "offset" in tool.parameters.get("properties", {}):
        offset = args.get("offset") or 0
        start = (offset if isinstance(offset, int) else 0) + len(head)
        how = f"call {tool.name} with offset={start} to see them, or search for what you need"
    else:
        start = len(head)
        how = "run it again narrowed down (grep, head, tail, sed) to see them"
    omitted = len(output) - len(head) - len(tail)
    return (
        f"{head}\n[... {omitted} chars omitted (chars {start}-{start + omitted}): you have NOT "
        f"seen them; {how}. Do not guess. ...]\n{tail}"
    )


def _chars(messages: list[Message]) -> int:
    return sum(len(json.dumps(m)) for m in messages)


@dataclass
class Result:
    reply: str  # last visible reply
    turns: int  # LLM calls made
    done: bool
    reason: str  # "answered", "empty", "length", "over_budget" or "max_turns"


class Agent:
    def __init__(
        self,
        send: SendFn,
        tools: list[Tool] | None = None,
        max_turns: int = 10,
        system: str = SYSTEM_PROMPT,
        memory: Memory | None = None,
        on_tool: Callable[[ToolCall, str], None] | None = None,
    ):
        """`on_tool` sees each tool call and the result the model gets, e.g. to show progress."""
        if max_turns < 1:
            raise ValueError("max_turns must be at least 1")
        self.send = send
        self.tools = {tool.name: tool for tool in tools or []}
        self.max_turns = max_turns
        self.system = system
        self.memory = memory or Memory()
        self.on_tool = on_tool
        self.tools["save_note"] = Tool(
            "save_note",
            "Record a short fact you will need later. Notes are never removed.",
            {"type": "object", "properties": {"note": {"type": "string"}}, "required": ["note"]},
            self.memory.save_note,
        )

    def run(self, task: str) -> Result:
        """Call the LLM, running its tool calls, until it answers or the budget is spent."""
        task_message = {"role": "user", "content": task}
        self.memory.messages.append(task_message)
        system = {"role": "system", "content": self.system}
        schemas = [tool.schema() for tool in self.tools.values()]
        overhead = len(json.dumps(system)) + len(json.dumps(schemas))
        text = ""

        for turn in range(1, self.max_turns + 1):
            self.memory.fit(task_message, overhead)
            if self.memory.estimate(overhead) > self.memory.max_tokens:
                return Result(text, turn - 1, done=False, reason="over_budget")
            request = [system, *self.memory.messages]
            request_chars = overhead + _chars(self.memory.messages)
            try:
                reply = self.send(request, schemas)
            except Exception:
                self._forget_unanswered(task_message)
                raise
            self.memory.calibrate(reply.prompt_tokens, request_chars)
            text = reply.content.strip()

            # A cut-off reply may hold a half-written tool call, so none of it is kept or run.
            if reply.finish_reason == "length":
                self._forget_unanswered(task_message)
                return Result(text, turn, done=False, reason="length")

            message: Message = {"role": "assistant", "content": reply.content}
            if reply.reasoning:
                message["reasoning_content"] = reply.reasoning
            if reply.tool_calls:
                message["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                    for call in reply.tool_calls
                ]
            self.memory.messages.append(message)

            if not reply.tool_calls:
                return Result(text, turn, done=bool(text), reason="answered" if text else "empty")

            for call in reply.tool_calls:
                output = self._call(call)
                if self.on_tool:
                    self.on_tool(call, output)
                self.memory.messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": output}
                )

        return Result(self._final_answer(system, task_message, overhead) or text,
                      self.max_turns, done=False, reason="max_turns")

    def _final_answer(self, system: Message, task_message: Message, overhead: int) -> str:
        """One more call without tools, so running out of turns still gives an answer."""
        self.memory.messages.append({"role": "user", "content": FINAL_ANSWER})
        self.memory.fit(task_message, overhead)
        try:
            reply = self.send([system, *self.memory.messages], [])
        except Exception:
            self.memory.messages.pop()
            return ""
        if reply.finish_reason == "length" or not reply.content.strip():
            self.memory.messages.pop()
            return ""
        self.memory.messages.append({"role": "assistant", "content": reply.content})
        return reply.content.strip()

    def _forget_unanswered(self, task_message: Message) -> None:
        if self.memory.messages and self.memory.messages[-1] is task_message:
            self.memory.messages.pop()

    def _call(self, call: ToolCall) -> str:
        """Run one tool call. Failures are returned as text so the model can correct itself."""
        tool = self.tools.get(call.name)
        if tool is None:
            return f"Error: unknown tool {call.name!r}"
        try:
            args = json.loads(call.arguments or "{}")
            output = tool.run(**args)
        except Exception as exc:
            return f"Error: {type(exc).__name__}: {exc}"
        return output if tool.paged else truncate(output, tool, args)
