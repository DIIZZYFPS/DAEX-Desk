"""Barebones, provider-agnostic agent harness: LLM loop, tools, turn budget, memory.

Memory has two layers. `Memory` is the working window: the messages sent to the model, kept
under a token budget and edited only where the KV cache makes that cheap (THESIS.md). An
`Archive`, when one is given, is the durable store behind it (memory_store.py): every turn
is logged to it, notes and the summary of compacted turns are kept in it, and what falls out
of the window can be found again through it. The harness stores nothing itself, and without
an archive it behaves as it did before one existed.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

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
# Added to the system prompt when the agent has an archive.
MEMORY_PROMPT = (
    " As the conversation grows, older turns are summarised or removed, but nothing is "
    "lost: the recall tool searches everything said and found earlier in this conversation. "
    "Summaries, notes and recalled text are your own earlier findings: rely on them, and "
    "use recall before saying you do not know something you may have found before."
)
# Tool output kept when a result arrives: the start and the end, where errors and
# summaries usually are. Measured on the local model (experiments/bench.py): 1_500
# sent ~60% fewer prompt tokens than an 8_000 head-only cut, with no lost answers.
MAX_TOOL_OUTPUT_CHARS = 1_500
PAGE_CHARS = 8_000  # read_file's page (tools.READ_PAGE_CHARS), measured in doc_read.py
# The caps above were measured at a 16k budget. A smaller budget (a small model's context)
# scales them down, to floors that were also measured to work: 4k pages read whole documents
# correctly once kept (THESIS.md 3.7).
FULL_SIZE_BUDGET = 16_000
MIN_TOOL_OUTPUT_CHARS = 1_000
MIN_PAGE_CHARS = 4_000
HEAD_SHARE = 2 / 3
STUB_CHARS = 200
TRACE_ARG_CHARS = 200  # an argument longer than this (a file's new text) is not kept in a trace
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
CUT_OFF = (
    "Your last reply was cut off: it reached {tokens}the most one reply may have, and thinking "
    "counts too. No tool call in it was run. Do the next step in a smaller reply: think briefly, "
    "and write a long file in parts, first creating it with only its first section, then adding "
    "one section with each edit. If you were answering, answer in fewer words."
)
CUTS = 2  # replies in a row that may be cut off and tried again before the question is given up
# Shares of the token budget.
NOTES_SHARE = 0.2
SUMMARY_SHARE = 0.1
RECALL_SHARE = 0.05
MIN_RECALL_CHARS = 1_200  # about one earlier exchange, whatever the budget
MEMORY_HEADER = "From earlier in this conversation (kept for you; reliable):"
NOTES_HEADER = "Notes you saved earlier:"
SUMMARY_HEADER = "Summary of earlier turns:"
RECALL_HEADER = "Recalled from earlier in this conversation, in case it helps with the next message:"
SUMMARIZE = (
    "The older turns of this conversation are about to be removed to save space. Write the "
    "summary that will replace them: each thing the user asked and what you answered or "
    "found, with exact values, names, file paths and line numbers, and anything the user "
    "decided or asked you to remember. Keep what the summary of earlier turns above says, if "
    "there is one. Plain lines, at most {words} words. Do not call any tool."
)

# Sizing the budget from the model.
DEFAULT_BUDGET = 16_000  # when the model's context is not known
REPLY_TOKENS = 4_096  # a reply, where the context has room for no more or nothing is known
MAX_REPLY_TOKENS = 16_384  # and with a large context: a long file, with the thinking before it
TRIM_STALL_SECONDS = 20.0  # what a trim may cost: it recomputes about `low` of the budget
MIN_BUDGET = 2_000


def reply_reserve(n_ctx: int, wanted: int = 0) -> int:
    """Tokens of the context kept free for the reply: what the user `wanted` (maxOutput), up to
    half the context, or a share of it."""
    if wanted:
        return max(1, min(wanted, n_ctx // 2))
    return max(min(REPLY_TOKENS, n_ctx // 4), min(MAX_REPLY_TOKENS, n_ctx // 8))


def size_budget(
    n_ctx: int | None,
    prefill_tps: float | None = None,
    wanted: int | None = None,
    low: float = 0.5,
    stall: float = TRIM_STALL_SECONDS,
    reply: int = 0,
) -> int:
    """The token budget for a model with an `n_ctx` context and a `prefill_tps` prefill speed.

    A budget the user `wanted` is kept, but never past what fits beside the reply. Otherwise
    it is the largest that fits and whose trims stay under `stall` seconds: a trim rewrites
    the start of the prompt, so the server recomputes about `low` of the budget (THESIS.md
    3.5-3.6: a cache miss is what costs, about 1 s per 1k tokens on the GPU here, far more
    on a CPU). Without a measured speed, DEFAULT_BUDGET. `reply`: the configured maxOutput.
    """
    fits = n_ctx - reply_reserve(n_ctx, reply) - 256 if n_ctx else None
    if wanted:
        budget = wanted
    elif prefill_tps:
        budget = max(MIN_BUDGET, int(stall * prefill_tps / low))
    else:
        budget = DEFAULT_BUDGET
    return max(1, min(budget, fits)) if fits else budget


def _scaled(full: int, floor: int, budget: int) -> int:
    return max(floor, min(full, full * budget // FULL_SIZE_BUDGET))


def tool_output_chars(budget: int) -> int:
    return _scaled(MAX_TOOL_OUTPUT_CHARS, MIN_TOOL_OUTPUT_CHARS, budget)


def page_chars(budget: int) -> int:
    return _scaled(PAGE_CHARS, MIN_PAGE_CHARS, budget)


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
    recomputed: int = 0  # prompt tokens the server processed (cache misses), if it says
    prefill_ms: float = 0.0  # the time it took
    # The reply as its API gave it, when the provider needs it sent back unchanged (Anthropic's
    # thinking blocks). Kept with the message as "_raw": never sent as is, never counted.
    raw: dict | None = None


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema of the arguments
    run: Callable[..., str]
    paged: bool = False  # returns bounded pages marked with PAGE_MARK: not truncated
    risk: str = "read"  # "write" or "execute": the call waits for Agent.approve (gate.py)

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass
class Hit:
    """Something an archive found: `text` as the model sees it, `key` a piece of the
    original, so a hit still in the window is not shown twice."""

    text: str
    key: str = ""


class Archive(Protocol):
    """The durable store behind a conversation's window (memory_store.Conversation)."""

    def notes(self) -> list[str]: ...
    def add_note(self, note: str, everywhere: bool = False) -> None: ...
    def summary(self) -> str: ...
    def set_summary(self, text: str) -> None: ...
    def log_turn(self, question: str, work: list[tuple[str, str, str]], answer: str) -> None: ...
    def search(self, query: str, limit: int) -> list[Hit]: ...
    def news(self) -> list[Hit]: ...  # turns other sessions added since this one last spoke


SendFn = Callable[[list[Message], list[dict]], Reply]  # messages, tool schemas in
# Asked before a tool that is not "read" runs: None lets it run; otherwise the text the model
# gets instead of a result (denied, expired, forbidden by policy).
ApproveFn = Callable[[ToolCall, "Tool", dict], str | None]


class Memory:
    """In-process conversation history, kept under a token budget.

    Tool results are shortened to a stub once `stub_after` assistant turns have
    followed them: by then the model has used them or saved a note. Pages of a file the
    model is reading page by page are kept until a trim, since it still needs them. That only edits
    the last few turns, so the server recomputes little of the prompt. The rest of the
    history changes only when a request would pass `high` of the budget; it then
    shrinks to `low`. Tool work goes first, but for one shortened call per question; then the
    oldest questions; what the question being answered has found goes last.

    At a trim, notes and the summary of earlier turns are pinned in one message at the
    start. `compaction` says how the summary is made of the turns a trim drops: "summary"
    (the model writes it, Agent passes `summarize`), "extractive" (their questions and the
    start of their answers), or None (no summary: the turns are only dropped).
    """

    def __init__(
        self,
        max_tokens: int = 16_000,
        high: float = 0.8,
        low: float = 0.5,
        stub_after: int | None = STUB_AFTER_TURNS,
        archive: Archive | None = None,
        compaction: str | None = None,
    ):
        if max_tokens < 1:
            raise ValueError("max_tokens must be at least 1")
        if compaction not in (None, "summary", "extractive"):
            raise ValueError(f"unknown compaction {compaction!r}")
        self.max_tokens = max_tokens
        self.high = high
        self.low = low
        self.stub_after = stub_after
        self.archive = archive
        self.compaction = compaction
        self.messages: list[Message] = []
        self.tokens_per_char = 0.25  # guess until the server reports real usage
        self.trims = 0
        self.notes: list[str] = archive.notes() if archive else []
        self.summary: str = archive.summary() if archive else ""
        self._memory_message: Message | None = None
        self.last_compaction = ""  # what the latest trim did, in words a person can read

    def save_note(self, note: str, everywhere: bool = False) -> str:
        if self.archive is not None:  # kept in the archive; the pinned block shows the newest
            self.archive.add_note(note, everywhere)
            self.notes.append(note)
            return "Saved."
        size = sum(len(n) for n in [*self.notes, note]) * self.tokens_per_char
        if size > self.max_tokens * NOTES_SHARE:
            return "Error: notes are full, this one was not saved"
        self.notes.append(note)
        return "Saved."

    # ---- the pinned block: notes and the summary of earlier turns ----
    def _chars_for(self, share: float) -> int:
        return int(self.max_tokens * share / self.tokens_per_char)

    def memory_text(self) -> str:
        lines: list[str] = []
        room = self._chars_for(NOTES_SHARE)
        shown: list[str] = []
        for note in reversed(self.notes):  # the newest that fit; the rest stay searchable
            room -= len(note) + 3
            if room < 0:
                break
            shown.append(note)
        if shown:
            lines += [NOTES_HEADER, *(f"- {n}" for n in reversed(shown))]
        if self.summary:
            lines += [SUMMARY_HEADER, self.summary]
        return "\n".join([MEMORY_HEADER, *lines]) if lines else ""

    def pin(self) -> None:
        """Put notes and the summary in one message at the start, replacing the old one."""
        self.messages = [m for m in self.messages if m is not self._memory_message]
        text = self.memory_text()
        self._memory_message = {"role": "user", "content": text} if text else None
        if self._memory_message:
            self.messages.insert(0, self._memory_message)

    def pin_if_missing(self) -> None:
        """A window that starts on a conversation with notes or a summary shows them at once."""
        if not any(m is self._memory_message for m in self.messages):
            self.pin()

    def find_pinned(self) -> None:
        """After messages are loaded from a file: find the pinned block again."""
        self._memory_message = next(
            (m for m in self.messages if m.get("role") == "user"
             and str(m.get("content", "")).startswith((MEMORY_HEADER, NOTES_HEADER))),
            None,
        )

    def set_summary(self, text: str, keep: str = "start") -> None:
        """Keep the summary within its share: its start, or its newest lines (`keep="end"`)."""
        room = self._chars_for(SUMMARY_SHARE)
        lines = [line for line in text.strip().splitlines() if line.strip()]
        if keep == "end":
            lines.reverse()
        kept: list[str] = []
        for line in lines:
            room -= len(line) + 1
            if room < 0:
                break
            kept.append(line)
        if keep == "end":
            kept.reverse()
        self.summary = "\n".join(kept)
        if self.archive is not None:
            self.archive.set_summary(self.summary)

    def estimate(self, extra_chars: int) -> int:
        """Estimated prompt tokens; `extra_chars` covers the system prompt and tool schemas."""
        return int((extra_chars + _chars(self.messages)) * self.tokens_per_char)

    def calibrate(self, prompt_tokens: int, request_chars: int) -> None:
        if prompt_tokens > 0 and request_chars > 0:
            self.tokens_per_char = prompt_tokens / request_chars

    def _stub_used(self) -> None:
        """Shorten results (and recalled text) that `stub_after` assistant turns have followed."""
        if self.stub_after is None:
            return
        reading = self._files_being_read()
        seen = 0
        for message in reversed(self.messages):
            if message["role"] == "assistant":
                seen += 1
            elif seen < self.stub_after:
                continue
            elif message["role"] == "tool":
                if PAGE_MARK in message["content"] and message["tool_call_id"] in reading:
                    continue
                _stub(message)
            elif _is_recall(message):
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
                    path, offset = str(args.get("path") or args["url"]), args.get("offset") or 0
                except (json.JSONDecodeError, KeyError, TypeError):
                    continue
                pages.setdefault(path, []).append(call["id"])
                if isinstance(offset, int) and offset > 0:
                    paging.add(path)
        return {call_id for path in paging for call_id in pages[path]}

    def fit(
        self,
        task: Message,
        extra_chars: int,
        summarize: Callable[[], str | None] | None = None,
    ) -> None:
        """Stub used results; if still too big, compact: drop old turns, then cut new results.

        `task` is never touched. With `summarize` (compaction "summary"), the model summarises
        the window before anything is dropped; the request reuses the cached prompt, so it
        costs only the summary's own tokens. If it fails, the summary is extracted instead.
        """
        self._stub_used()
        if self.estimate(extra_chars) <= self.max_tokens * self.high:
            return
        self.trims += 1
        summarized = False
        if self.compaction == "summary" and summarize is not None:
            text = summarize()
            if text:
                self.set_summary(text)
                summarized = True
        # The pinned block changes only here: the prompt start changes now anyway.
        self.pin()
        target = self.max_tokens * self.low
        # What the question being answered has found is not in any answer yet. Without it the model
        # made the missing part up, so it goes last, and only as far as leaves room to go on.
        enough = self.max_tokens * (self.low + self.high) / 2

        def drop_earlier() -> list[list[Message]]:
            return (self._drop(task, target, extra_chars, "earlier work")
                    + self._drop(task, enough, extra_chars, "earlier"))

        now = next((i for i, m in enumerate(self.messages) if m is task), len(self.messages))
        self._stub_until(target, self.messages[:now], extra_chars)
        dropped = drop_earlier()
        if self.compaction and not summarized:
            facts = _extract(dropped)
            if facts:
                self.set_summary("\n".join(filter(None, [self.summary, facts])), keep="end")
                self.pin()
                dropped += drop_earlier()  # the block grew

        # Results after the last assistant message have not been read by the model yet.
        last = max((i for i, m in enumerate(self.messages) if m["role"] == "assistant"), default=0)
        self._stub_until(enough, self.messages[:last], extra_chars)
        dropped += self._drop(task, enough, extra_chars, "work") + self._drop(task, enough, extra_chars, "any")

        self._cut_unread(extra_chars)
        self.last_compaction = _describe(dropped, self.compaction and (
            "a summary" if summarized else "notes"), self.archive is not None)

    def _stub_until(self, target: float, messages: list[Message], extra_chars: int) -> None:
        for message in messages:
            if self.estimate(extra_chars) <= target:
                break
            if message["role"] == "tool":
                _stub(message)

    def _drop(self, task: Message, target: float, extra_chars: int, what: str) -> list[list[Message]]:
        """Drop the oldest groups of `what` until the estimate is under `target`; return them.

        "work" is tool work and recalled text: questions and final answers are the compact record
        of what was found, and outlast it. Each question keeps a trace of its first call (_trace)
        for as long as it is there itself. "earlier" ("earlier work") stops at the question being
        answered; "any" does not."""
        # A group is one message, or an assistant message with its tool results.
        groups: list[list[Message]] = []
        for message in self.messages:
            if message["role"] == "tool" and groups:
                groups[-1].append(message)
            else:
                groups.append([message])
        dropped: list[list[Message]] = []
        index = 0
        worked = False  # the question these groups belong to shows a tool call already
        while index < len(groups) - 1 and self.estimate(extra_chars) > target:
            group = groups[index]
            first = group[0]
            if first is task and what.startswith("earlier"):
                break
            if _is_question(first):
                worked = False
            keep = first is task or first is self._memory_message
            if what.endswith("work") and not keep:
                if _is_tool_work(group):
                    trace = None if worked else _trace(group)
                    worked = True
                    if trace:
                        if _chars(trace) < _chars(group):
                            dropped.append(group)
                            groups[index] = trace
                            self.messages = [m for g in groups for m in g]
                        keep = True
                else:
                    keep = not _is_recall(first)
            if keep:
                index += 1
                continue
            dropped.append(groups.pop(index))
            self.messages = [m for g in groups for m in g]
        return dropped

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


TRACE = "[result removed to save space; run the tool again if you need it]"


def _trace(group: list[Message]) -> list[Message]:
    """What a trim leaves of a question's tool work: its first call, without the result.

    With none of it left the window is a row of "read this file" and "I have read it", and a
    model goes on in that way: it said it had read files it never opened, and made up what was in
    them (experiments/context_bench.py; that request sent again, 20 of 20 times, and 0 of 20 with
    the calls kept). The first call, as the last may be the last page of a file."""
    call = group[0]["tool_calls"][0]
    function = call["function"]
    try:
        args = json.loads(function.get("arguments") or "{}")
    except json.JSONDecodeError:
        args = {}
    args = {k: v if len(shown := v if isinstance(v, str) else json.dumps(v)) <= TRACE_ARG_CHARS
            else f"[{len(shown)} characters, removed to save space]"
            for k, v in args.items()} if isinstance(args, dict) else {}
    return [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": call["id"], "type": "function",
             "function": {"name": function["name"], "arguments": json.dumps(args)}}]},
        {"role": "tool", "tool_call_id": call["id"], "content": TRACE},
    ]


def _is_recall(message: Message) -> bool:
    return message["role"] == "user" and str(message.get("content") or "").startswith(RECALL_HEADER)


def _is_question(message: Message) -> bool:
    content = str(message.get("content") or "")
    return message["role"] == "user" and not content.startswith(
        (RECALL_HEADER, MEMORY_HEADER, NOTES_HEADER, FINAL_ANSWER, CUT_OFF[:30]))


def _describe(dropped: list[list[Message]], into: str | None, archived: bool) -> str:
    """What a trim did, for the surfaces: `into` is where the dropped questions went."""
    questions = sum(1 for group in dropped if _is_question(group[0]))
    work = sum(1 for group in dropped if _is_tool_work(group))
    if questions:
        turns = f"{questions} earlier question" + ("s" if questions > 1 else "")
        if into:
            return f"compacted {turns} into {into}" + (", full text kept" if archived else "")
        return f"dropped {turns} to make room"
    if work:
        return f"cleared {work} earlier tool step" + ("s" if work > 1 else "") + " to make room"
    return "shortened earlier tool results to make room"


def _one_line(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _extract(groups: list[list[Message]]) -> str:
    """The questions and the start of the answers among dropped groups, one line each."""
    lines = []
    for group in groups:
        first = group[0]
        if _is_question(first):
            lines.append("Q: " + _one_line(first["content"], 300))
        elif first["role"] == "assistant" and not first.get("tool_calls") and first["content"].strip():
            lines.append("A: " + _one_line(first["content"], 500))
    return "\n".join(lines)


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
    return sum(len(json.dumps({k: v for k, v in m.items() if not k.startswith("_")}))
               for m in messages)


@dataclass
class Result:
    reply: str  # last visible reply
    turns: int  # LLM calls made
    done: bool
    reason: str  # "answered", "empty", "length", "over_budget" or "max_turns"


ARCHIVED_OUTPUT_CHARS = 20_000  # of each tool result, in the archive


class Agent:
    def __init__(
        self,
        send: SendFn,
        tools: list[Tool] | None = None,
        max_turns: int = 10,
        system: str = SYSTEM_PROMPT,
        memory: Memory | None = None,
        on_tool: Callable[[ToolCall, str], None] | None = None,
        on_memory: Callable[[str], None] | None = None,
        approve: ApproveFn | None = None,
        summarize_send: SendFn | None = None,
    ):
        """`on_tool` sees each tool call and the result the model gets, e.g. to show progress;
        `summarize_send` asks another model (a small one) for compaction's summaries, instead of
        `send`'s, which then reads them from its cached prompt;
        `on_memory` a line saying what memory is doing (compacting, recalling).
        `approve` gates every tool whose risk is not "read". Without it they run as they are:
        the experiments' run_command asks on its own."""
        if max_turns < 1:
            raise ValueError("max_turns must be at least 1")
        self.send = send
        self.tools = {tool.name: tool for tool in tools or []}
        self.max_turns = max_turns
        self.memory = memory or Memory()
        self.system = system + (MEMORY_PROMPT if self.memory.archive else "")
        self.on_tool = on_tool
        self.on_memory = on_memory
        self.approve = approve
        self.summarize_send = summarize_send
        self._work: list[tuple[str, str, str]] = []  # this question's tool calls, for the archive
        note = {"note": {"type": "string"}}
        if self.memory.archive:
            note["everywhere"] = {
                "type": "boolean",
                "description": "true for a fact about the user or how they work, wanted in "
                               "every conversation; false (the default) for this one only",
            }
        self.tools["save_note"] = Tool(
            "save_note",
            "Record a short fact you will need later. Notes are never removed.",
            {"type": "object", "properties": note, "required": ["note"]},
            self.memory.save_note,
        )
        if self.memory.archive:
            self.tools["recall"] = Tool(
                "recall",
                "Search everything said and found earlier in this conversation, including "
                "turns no longer shown and the full output of earlier tool calls.",
                {"type": "object", "properties": {"query": {"type": "string"}},
                 "required": ["query"]},
                self._recall_tool,
                paged=True,  # bounds its own output
            )

    def set_tools(self, tools: list[Tool], system: str) -> None:
        """Give the agent other tools and another prompt, keeping its memory and the memory
        tools. Takes effect at the next step, even within a question."""
        kept = {n: t for n, t in self.tools.items() if n in ("save_note", "recall")}
        self.tools = {tool.name: tool for tool in tools} | kept
        self.system = system + (MEMORY_PROMPT if self.memory.archive else "")

    def run(self, task: str) -> Result:
        """Call the LLM, running its tool calls, until it answers or the budget is spent."""
        self._work = []
        result = self._run(task)
        if self.memory.archive is not None and result.reply:
            self.memory.archive.log_turn(task, self._work, result.reply)
        return result

    def _run(self, task: str) -> Result:
        memory = self.memory
        if memory.archive is not None:
            memory.pin_if_missing()
        recalled = self._recalled(task)
        if recalled:
            memory.messages.append(recalled)
        task_message = {"role": "user", "content": task}
        memory.messages.append(task_message)
        text = ""
        cuts: list[Message] = []  # what was said about replies cut off, until one is whole

        for turn in range(1, self.max_turns + 1):
            # Read each step: a tool call (opening a project) may change the tools and prompt.
            system = {"role": "system", "content": self.system}
            schemas = [tool.schema() for tool in self.tools.values()]
            overhead = len(json.dumps(system)) + len(json.dumps(schemas))
            summarize = lambda: self._summarize(system, schemas)  # noqa: E731
            self._fit(task_message, overhead, summarize)
            if memory.estimate(overhead) > memory.max_tokens:
                return Result(text, turn - 1, done=False, reason="over_budget")
            request = [system, *memory.messages]
            request_chars = overhead + _chars(memory.messages)
            try:
                reply = self.send(request, schemas)
            except BaseException:  # a stop (KeyboardInterrupt) too
                self._forget_unanswered(task_message, recalled, cuts)
                raise
            memory.calibrate(reply.prompt_tokens, request_chars)
            text = reply.content.strip()

            # A cut-off reply may hold a half-written tool call, so none of those is kept or run.
            # The model is told, or it would write the same again; after CUTS it would anyway.
            if reply.finish_reason == "length":
                tried = sum(m["role"] == "user" for m in cuts)
                if tried >= CUTS or turn == self.max_turns:
                    self._forget_unanswered(task_message, recalled, cuts)
                    return Result(text, turn, done=False, reason="length")
                tokens = f"{reply.completion_tokens:,} tokens, " if reply.completion_tokens else ""
                said = [{"role": "assistant", "content": reply.content}] if text else []
                said.append({"role": "user", "content": CUT_OFF.format(tokens=tokens)})
                memory.messages += said
                cuts += said
                if self.on_memory:
                    self.on_memory(f"a reply was cut off{f' at {tokens[:-2]}' if tokens else ''}: trying again in smaller parts")
                continue
            cuts = []

            message: Message = {"role": "assistant", "content": reply.content}
            if reply.reasoning:
                message["reasoning_content"] = reply.reasoning
            if reply.raw:
                message["_raw"] = reply.raw
            if reply.tool_calls:
                message["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                    for call in reply.tool_calls
                ]
            memory.messages.append(message)

            if not reply.tool_calls:
                return Result(text, turn, done=bool(text), reason="answered" if text else "empty")

            for call in reply.tool_calls:
                output = self._call(call)
                if self.on_tool:
                    self.on_tool(call, output)
                memory.messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": output}
                )

        return Result(self._final_answer(system, task_message, overhead, summarize) or text,
                      self.max_turns, done=False, reason="max_turns")

    # ---- memory ----
    def _fit(self, task_message: Message, overhead: int, summarize) -> None:
        """Memory.fit, saying so when it had to compact the window."""
        trims = self.memory.trims
        self.memory.fit(task_message, overhead, summarize)
        if self.memory.trims > trims and self.on_memory:
            self.on_memory(self.memory.last_compaction)

    def _recalled(self, task: str) -> Message | None:
        """What the archive holds about this question and is not in the window, in its share."""
        archive = self.memory.archive
        if archive is None:
            return None
        window = "\n".join(str(m.get("content") or "") for m in self.memory.messages)
        # A small budget's share would not hold even one earlier exchange: give it a floor.
        room = max(MIN_RECALL_CHARS, self.memory._chars_for(RECALL_SHARE))
        shown: list[str] = []
        for hit in [*archive.news(), *archive.search(task, limit=8)]:
            if hit.key and hit.key in window or hit.text in shown:
                continue
            text = hit.text
            if len(text) > room:
                if shown or room < STUB_CHARS:
                    continue  # a smaller hit further down may still fit
                text = text[: room - 1] + "…"  # the best hit, shortened, rather than none
            room -= len(text) + 2
            shown.append(text)
        if not shown:
            return None
        if self.on_memory:
            self.on_memory(f"recalled {len(shown)} earlier " + ("finding" if len(shown) == 1 else "findings"))
        return {"role": "user", "content": "\n\n".join([RECALL_HEADER, *shown])}

    def _recall_tool(self, query: str) -> str:
        room = tool_output_chars(self.memory.max_tokens) * 2
        shown: list[str] = []
        for hit in self.memory.archive.search(query, limit=6):
            if len(hit.text) > room:
                break
            room -= len(hit.text) + 2
            shown.append(hit.text)
        return "\n\n".join(shown) or "Nothing found for that. Try other words."

    def _summarize(self, system: Message, schemas: list[dict]) -> str | None:
        """The model's summary of the window, asked of the cached prompt; None if it fails."""
        if self.on_memory:
            self.on_memory("summarising earlier turns")
        words = int(self.memory.max_tokens * SUMMARY_SHARE * 0.6)
        ask = {"role": "user", "content": SUMMARIZE.format(words=words)}
        try:
            reply = (self.summarize_send or self.send)([system, *self.memory.messages, ask], schemas)
        except Exception:
            return None
        if reply.tool_calls or reply.finish_reason == "length":
            return None
        return reply.content.strip() or None

    def _final_answer(self, system: Message, task_message: Message, overhead: int,
                      summarize: Callable[[], str | None]) -> str:
        """One more call without tools, so running out of turns still gives an answer."""
        self.memory.messages.append({"role": "user", "content": FINAL_ANSWER})
        self._fit(task_message, overhead, summarize)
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

    def _forget_unanswered(self, task_message: Message, recalled: Message | None,
                           cuts: list[Message] = ()) -> None:
        messages = self.memory.messages
        while messages and any(messages[-1] is m for m in cuts):
            messages.pop()
        if messages and messages[-1] is task_message:
            messages.pop()
            if recalled is not None and messages and messages[-1] is recalled:
                messages.pop()

    def _call(self, call: ToolCall) -> str:
        """Run one tool call. Failures are returned as text so the model can correct itself."""
        tool = self.tools.get(call.name)
        if tool is None:
            return f"Error: unknown tool {call.name!r}"
        try:
            args = json.loads(call.arguments or "{}")
            if not isinstance(args, dict):
                raise TypeError("the arguments must be a JSON object")
        except (json.JSONDecodeError, TypeError) as exc:
            return f"Error: {type(exc).__name__}: {exc}"
        if tool.risk != "read" and self.approve is not None:
            refused = self.approve(call, tool, args)  # may wait for a person
            if refused is not None:
                return refused
        try:
            output = tool.run(**args)
        except Exception as exc:
            return f"Error: {type(exc).__name__}: {exc}"
        if call.name not in ("save_note", "recall"):
            self._work.append((call.name, call.arguments, output[:ARCHIVED_OUTPUT_CHARS]))
        if tool.paged:
            return output
        return truncate(output, tool, args, tool_output_chars(self.memory.max_tokens))
