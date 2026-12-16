"""Reading long documents: compare read_file designs on whole-document questions.

The trimming tuned in bench.py (start+end cut at 1,500 chars, stub after 2 turns) is
built for finding one fact in command output. Reading a whole document goes badly with
it: every page carries the same file ending, and earlier pages are stubbed while the
model still needs them. Each variant here changes one thing. The variants reproduce
their own behaviour whatever the harness does now; `harness` runs the harness as it is.

    python doc_read.py run --variants before,paged8k_all,harness --repeats 3 --out results/doc.jsonl
    python doc_read.py summary results/doc.jsonl

The documents are frozen copies in doc_corpus/ (THESIS.md and harness.py as they were
before this experiment, and three Icarus ADRs), so results stay comparable.
"""

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import daex  # noqa: E402
from bench import Sender, Strategy  # noqa: E402
from harness import PAGE_MARK, Agent, Memory, Tool, _stub  # noqa: E402
from tools import _resolve, read_only_tools  # noqa: E402

CORPUS = Path(__file__).resolve().parent / "doc_corpus"


@dataclass
class Variant:
    page: int | None = None  # None: read_file before this experiment (start+end cut at 1,500)
    outline: bool = False  # first page of a long .md/.py file starts with its outline
    keep_pages: bool = False  # pages are never stubbed after 2 turns (a trim still removes them)
    final_answer: bool = False  # when turns run out, one more call without tools


VARIANTS = {
    "before": Variant(),  # the harness before this experiment (.backup/harness.v4.py)
    "paged": Variant(page=4_000),
    "paged_keep": Variant(page=4_000, keep_pages=True),
    "paged_all": Variant(page=4_000, keep_pages=True, outline=True, final_answer=True),
    "paged8k_all": Variant(page=8_000, keep_pages=True, outline=True, final_answer=True),
    "harness": Variant(),  # the real harness.Agent and tools, unmodified
}
# Results written before the rename call the `before` variant "current".
ALIASES = {"current": "before"}


def outline(text: str, suffix: str) -> list[str]:
    """Headings (Markdown) or top-level defs and classes (Python), with char offsets."""
    pattern = r"^#{1,4} .+" if suffix == ".md" else r"^(?:class|def) \w+|^    def \w+"
    return [f"  offset {m.start()}: {m.group(0).strip()}" for m in re.finditer(pattern, text, re.M)]


def read_tool(root: Path, variant: Variant) -> Tool:
    root = root.resolve()
    size = variant.page
    schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "offset": {"type": "integer", "description": "Characters to skip"},
        },
        "required": ["path"],
    }

    if size is None:
        # Whole file from offset; harness.truncate then cuts it to 1,500 chars, start+end.
        def read_whole(path: str, offset: int = 0) -> str:
            return _resolve(root, path).read_text(errors="replace")[max(0, offset):]

        return Tool("read_file", "Read a text file. Paths are relative to the project folder.",
                    schema, read_whole)

    def read_page(path: str, offset: int = 0) -> str:
        target = _resolve(root, path)
        text = target.read_text(errors="replace")
        offset = max(0, offset)
        end = min(len(text), offset + size)
        head = ""
        if variant.outline and offset == 0 and len(text) > size:
            lines = outline(text, target.suffix)
            if lines:
                head = "Outline (pass the offset to read that part):\n" + "\n".join(lines) + "\n\n"
        if end >= len(text):
            footer = f"\n{PAGE_MARK} {offset}-{end} of {len(text)}; end of file]"
        else:
            footer = (f"\n{PAGE_MARK} {offset}-{end} of {len(text)}. You have NOT seen the rest: "
                      f"read_file with offset={end} for the next page.]")
        return head + text[offset:end] + footer

    return Tool("read_file",
                f"Read a text file, {size} characters per call. Paths are relative to the project folder.",
                schema, read_page, paged=True)


class PageMemory(Memory):
    """Stubs every result 2 turns old, or every result but pages (keep_pages)."""

    def __init__(self, keep_pages: bool, **kw):
        super().__init__(**kw)
        self.keep_pages = keep_pages

    def _stub_used(self) -> None:
        seen = 0
        for message in reversed(self.messages):
            if message["role"] == "assistant":
                seen += 1
            elif message["role"] == "tool" and seen >= self.stub_after:
                if not (self.keep_pages and PAGE_MARK in message["content"]):
                    _stub(message)


class DocAgent(Agent):
    def __init__(self, variant: Variant, **kw):
        self.variant = variant
        super().__init__(**kw)

    def _final_answer(self, *args) -> str:
        return super()._final_answer(*args) if self.variant.final_answer else ""


def grade(*patterns, never=()):
    def check(text: str) -> tuple[bool, list[str]]:
        missing = [p for p in patterns if not re.search(p, text, re.I | re.S)]
        wrong = [p for p in never if re.search(p, text, re.I | re.S)]
        return not missing and not wrong, missing + [f"WRONG:{w}" for w in wrong]
    return check


TASKS = {
    "thesis_argument": (
        "Tell me the argument of THESIS.md, with the evidence it gives.",
        grade(r"\bend\b|tail", r"52|60 ?%", r"tool (work|calls?|results?)", r"cache miss|depth",
              never=[r"eager stub\w*[^.\n]{0,80}(not kept|left out|dropped|rejected|no measurable)"]),
    ),
    "thesis_facts": (
        "From THESIS.md: what output cap did the shipped harness use, how did the cache hit "
        "rate change when the new trimming was ported into the harness, in how many long "
        "sessions did the model use save_note, and what was the largest RAM-cache entry in "
        "the KV-depth test?",
        grade(r"1,?500", r"54 ?%.{0,80}62 ?%", r"2 (of|out of|/) ?25", r"635"),
    ),
    "adr2_summary": (
        "Summarize 0002-project-teams-channel-and-budgets.md: the initial budget defaults, the "
        "tools the channel MCP server offers, and why an open group chat was rejected.",
        grade(r"\b6\b", r"\b20\b", r"\b100\b", "team_send", "team_inbox", "handoff", "ask_lead", "square"),
    ),
    "adr4_secrets": (
        "From 0004-profiles-secrets-setup-and-extensions.md: which secret stores are used and in "
        "what order, how is an existing .env migrated, and what does a service do if it starts "
        "before the keyring is unlocked?",
        grade(r"keyring|secret service", r"encrypted", r"import-env", r"retr|backoff|waiting for secrets"),
    ),
    "harness_fit": (
        "In harness.py, explain step by step what Memory.fit does, in order.",
        grade(r"stub", r"note", r"tool (work|call)", r"unread|not (yet )?read|_cut_unread"),
    ),
    "adr3_needle": (
        "In 0003-portal-stream-api-and-surfaces.md, how does a client catch up on events it "
        "missed after reconnecting?",
        grade(r"since", r"replay"),
    ),
}


def run_one(docs: Path, variant_name: str, task_name: str, max_turns: int) -> dict:
    variant = VARIANTS[variant_name]
    question, check = TASKS[task_name]
    send = Sender(Strategy())  # records server timings; changes nothing
    tools = read_only_tools(docs)
    tools = [read_tool(docs, variant) if t.name == "read_file" else t for t in tools]
    if variant_name == "harness":
        agent = Agent(send=send, tools=read_only_tools(docs), max_turns=max_turns,
                      system=daex.SYSTEM_PROMPT.format(root=docs), memory=Memory(max_tokens=16_000))
    else:
        agent = DocAgent(
        variant, send=send, tools=tools, max_turns=max_turns,
        system=daex.SYSTEM_PROMPT.format(root=docs),
        memory=PageMemory(variant.keep_pages, max_tokens=16_000),
        )
    started = time.time()
    try:
        result = agent.run(question)
        reply, reason, turns = result.reply, result.reason, result.turns
    except Exception as exc:  # noqa: BLE001
        reply, reason, turns = f"{type(exc).__name__}: {exc}", "error", len(send.stats)
    ok, problems = check(reply)
    reads = sum(
        1 for m in agent.memory.messages for c in m.get("tool_calls") or []
        if c["function"]["name"] == "read_file"
    )
    return {
        "variant": variant_name, "task": task_name, "correct": ok, "problems": problems,
        "reason": reason, "turns": turns, "reads": reads, "trims": agent.memory.trims,
        "sent": sum(s["prompt"] for s in send.stats),
        "recomputed": sum(s["prompt_n"] for s in send.stats),
        "peak": max((s["prompt"] for s in send.stats), default=0),
        "seconds": round(time.time() - started, 1), "reply": reply,
    }


def summary(path: Path) -> None:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    for r in rows:
        r["variant"] = ALIASES.get(r["variant"], r["variant"])
    variants = list(dict.fromkeys(r["variant"] for r in rows))
    tasks = list(dict.fromkeys(r["task"] for r in rows))
    avg = lambda xs: sum(xs) / len(xs) if xs else 0  # noqa: E731
    print(f"{'variant':13} {'correct':>9} {'out of turns':>12} {'turns':>6} {'reads':>6} "
          f"{'sent':>8} {'recomp':>7} {'peak':>6} {'secs':>6}")
    for v in variants:
        rs = [r for r in rows if r["variant"] == v]
        print(f"{v:13} {sum(r['correct'] for r in rs):>4}/{len(rs):<4} "
              f"{sum(r['reason'] in ('max_turns', 'final_answer', 'empty', 'error') for r in rs):>12} "
              f"{avg([r['turns'] for r in rs]):>6.1f} {avg([r['reads'] for r in rs]):>6.1f} "
              f"{avg([r['sent'] for r in rs]):>8.0f} {avg([r['recomputed'] for r in rs]):>7.0f} "
              f"{avg([r['peak'] for r in rs]):>6.0f} {avg([r['seconds'] for r in rs]):>6.1f}")
    print("\ncorrect per task:")
    print(f"{'task':16} " + " ".join(f"{v:>12}" for v in variants))
    for t in tasks:
        cells = []
        for v in variants:
            rs = [r for r in rows if r["variant"] == v and r["task"] == t]
            cells.append(f"{sum(r['correct'] for r in rs)}/{len(rs)}")
        print(f"{t:16} " + " ".join(f"{c:>12}" for c in cells))
    print("\nfailures:")
    for r in rows:
        if not r["correct"]:
            print(f"  {r['variant']:12} {r['task']:16} {r['reason']:12} turns={r['turns']:<3} {r['problems']}")


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--docs", type=Path, default=CORPUS)
    run.add_argument("--variants", default=",".join(VARIANTS))
    run.add_argument("--tasks", default=",".join(TASKS))
    run.add_argument("--repeats", type=int, default=3)
    run.add_argument("--max-turns", type=int, default=15)
    run.add_argument("--out", type=Path, required=True)
    sm = sub.add_parser("summary")
    sm.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.cmd == "summary":
        return summary(args.path)
    # Interleaved, so server state drifts evenly across variants.
    for repeat in range(args.repeats):
        for task in args.tasks.split(","):
            for variant in args.variants.split(","):
                row = run_one(args.docs, variant, task, args.max_turns)
                row["repeat"] = repeat
                with args.out.open("a") as out:
                    out.write(json.dumps(row) + "\n")
                print(f"r{repeat} {task:16} {variant:12} ok={row['correct']!s:5} {row['reason']:12} "
                      f"turns={row['turns']:<3} sent={row['sent']:<6} {row['seconds']}s", flush=True)


if __name__ == "__main__":
    main()
