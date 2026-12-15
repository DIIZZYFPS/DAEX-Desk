"""Compare tool-output trimming strategies on the local model.

Measures per run: correct answer, turns, prompt tokens sent (context size), tokens the
server had to recompute (cache misses, `timings.prompt_n`), and wall time.

    python bench.py run --strategies baseline,noreason --repeats 2 --out results/a.jsonl
    python bench.py summary results/a.jsonl
"""

import argparse
import json
import re
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import Agent, Memory, Reply, ToolCall  # noqa: E402
from tools import read_file_tool, run_command_tool  # noqa: E402

import fixture_gen  # noqa: E402

ENDPOINT = "http://127.0.0.1:8080/v1/chat/completions"
FIXTURE = fixture_gen.ROOT


# ---------------------------------------------------------------- strategies
@dataclass
class Strategy:
    cap: int = 8_000  # tool output chars kept when a result arrives
    style: str = "head"  # "head" (current harness) or "headtail"
    drop_reasoning: bool = False  # never send earlier turns' reasoning back
    stub_after: int | None = None  # stub results once this many assistant turns old
    mem_tokens: int = 16_000
    spill: bool = False  # save cut command output to a file the model can read


STRATEGIES = {
    "baseline": Strategy(),
    "harness": Strategy(),  # the real harness.Agent, unmodified
    "unbounded": Strategy(cap=10**9, mem_tokens=120_000),
    "noreason": Strategy(drop_reasoning=True),
    "headtail3k": Strategy(cap=3_000, style="headtail"),
    "eager2": Strategy(stub_after=2),
    "combo": Strategy(cap=3_000, style="headtail", drop_reasoning=True, stub_after=2),
    "ht_eager": Strategy(cap=3_000, style="headtail", stub_after=2),
    "ht1500_eager": Strategy(cap=1_500, style="headtail", stub_after=2),
    "ht6000_eager": Strategy(cap=6_000, style="headtail", stub_after=2),
    "baseline_m6": Strategy(mem_tokens=6_000),
    "baseline_m5": Strategy(mem_tokens=5_000),
    "baseline_m4": Strategy(mem_tokens=4_000),
    "spill1500": Strategy(cap=1_500, style="headtail", stub_after=2, spill=True),
    "spill3000": Strategy(cap=3_000, style="headtail", stub_after=2, spill=True),
    "ht_eager_m6": Strategy(cap=3_000, style="headtail", stub_after=2, mem_tokens=6_000),
}


def truncate(output: str, cap: int, style: str, offset: int, tool: str, spill: str = "") -> str:
    if len(output) <= cap:
        return output
    if style == "head":
        return f"{output[:cap]}\n[cut: {len(output)} chars, first {cap} shown]"
    head = output[: cap * 2 // 3]
    tail = output[-(cap - len(head)) :]
    start, end = offset + len(head), offset + len(output) - len(tail)
    if spill:
        how = (f"the full output is saved in {spill}: read_file it with offset={start}, "
               f"or grep it with run_command")
    elif tool == "read_file":
        how = f"call read_file with offset={start} to see them, or search with run_command (grep -n)"
    else:
        how = "rerun the command piped through grep, head, tail or sed to see them"
    return (
        f"{head}\n[... {end - start} chars omitted (chars {start}-{end}) - you have NOT seen "
        f"them; {how}. Do not guess. ...]\n{tail}"
    )


class BenchMemory(Memory):
    def __init__(self, strategy: Strategy):
        super().__init__(max_tokens=strategy.mem_tokens, stub_after=strategy.stub_after)


class BenchAgent(Agent):
    def __init__(self, strategy: Strategy, **kw):
        self.strategy = strategy
        super().__init__(memory=BenchMemory(strategy), **kw)

    def _call(self, call: ToolCall) -> str:
        tool = self.tools.get(call.name)
        if tool is None:
            return f"Error: unknown tool {call.name!r}"
        try:
            args = json.loads(call.arguments or "{}")
            output = tool.run(**args)
        except Exception as exc:
            return f"Error: {type(exc).__name__}: {exc}"
        offset = int(args.get("offset", 0) or 0) if isinstance(args, dict) else 0
        spill = ""
        if self.strategy.spill and call.name != "read_file" and len(output) > self.strategy.cap:
            self.spilled = getattr(self, "spilled", 0) + 1
            spill = f".agent/out/{self.spilled}.txt"
            (FIXTURE / spill).parent.mkdir(parents=True, exist_ok=True)
            (FIXTURE / spill).write_text(output)
        return truncate(output, self.strategy.cap, self.strategy.style, offset, call.name, spill)


# ---------------------------------------------------------------- transport
class Sender:
    def __init__(self, strategy: Strategy):
        self.strategy = strategy
        self.stats: list[dict] = []

    def __call__(self, messages, tools) -> Reply:
        if self.strategy.drop_reasoning:
            for m in messages:  # same dicts as memory: removes it for good
                m.pop("reasoning_content", None)
        body = json.dumps(
            {"model": "x", "messages": messages, "tools": tools, "temperature": 0.6, "max_tokens": 8192}
        ).encode()
        req = urllib.request.Request(ENDPOINT, body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=900) as resp:
            data = json.load(resp)
        t = data.get("timings", {})
        u = data["usage"]
        self.stats.append(
            {
                "prompt": u["prompt_tokens"],
                "completion": u["completion_tokens"],
                "cache_n": t.get("cache_n", 0),
                "prompt_n": t.get("prompt_n", u["prompt_tokens"]),
            }
        )
        msg = data["choices"][0]["message"]
        return Reply(
            content=msg.get("content") or "",
            reasoning=msg.get("reasoning_content") or "",
            tool_calls=[
                ToolCall(c["id"], c["function"]["name"], c["function"]["arguments"])
                for c in msg.get("tool_calls") or []
            ],
            finish_reason=data["choices"][0]["finish_reason"],
            prompt_tokens=u["prompt_tokens"],
            completion_tokens=u["completion_tokens"],
        )


# ---------------------------------------------------------------- tasks
def has_all(*needles):
    return lambda text: all(n.lower() in text.lower() for n in needles)


TASKS = {
    "log_fatal": (
        "What error code is reported on the FATAL line of logs/server.log?",
        has_all("E4127"),
    ),
    "combine": (
        "Multiply the max_connections value in config/settings.ini by the RETRY_LIMIT "
        "constant in src/net.py. Give the result.",
        lambda t: "3933" in t.replace(",", ""),
    ),
    "docs_owners": (
        "Each of docs/design_1.md to docs/design_6.md has an 'owner:' field written in it. List the owner named in each file.",
        has_all("Mira Okafor", "Tobias Lund", "Priya Raman", "Sven Halvorsen", "Ana Castillo", "Kenji Mori"),
    ),
    "test_fail": (
        "Run tests/run.sh and tell me which test fails and the values in its assertion.",
        has_all("test_refund_rounding", "19.98", "19.99"),
    ),
    "incident": (
        "The service crashed. Investigate: (1) the error code on the FATAL line of "
        "logs/server.log, (2) the max_connections value in the [pool] section of "
        "config/settings.ini, (3) the RETRY_LIMIT constant in src/net.py, and (4) which test "
        "fails when running tests/run.sh, with its expected and actual values. Report all four.",
        has_all("E4127", "437", "test_refund_rounding", "19.98", "19.99"),
    ),
    "refunds": (
        "How many orders in data/orders.csv have status refunded?",
        None,  # filled in from the fixture
    ),
}


def run_one(strategy_name: str, task_name: str) -> dict:
    strategy = STRATEGIES[strategy_name]
    question, check = TASKS[task_name]
    if check is None:
        n = fixture_gen.refunded_count()
        check = lambda t: re.search(rf"\b{n}\b", t) is not None  # noqa: E731
    send = Sender(strategy)
    tools = [read_file_tool(FIXTURE), run_command_tool(FIXTURE, approve=lambda c: True)]
    if strategy_name == "harness":
        agent = Agent(send=send, tools=tools, max_turns=20)
    else:
        agent = BenchAgent(strategy, send=send, tools=tools, max_turns=20)
    started = time.time()
    error = None
    try:
        result = agent.run(question)
        reply, turns, reason = result.reply, result.turns, result.reason
    except Exception as exc:
        reply, turns, reason, error = "", len(send.stats), "error", repr(exc)
    return {
        "strategy": strategy_name,
        "task": task_name,
        "correct": bool(reply) and check(reply),
        "reason": reason,
        "turns": turns,
        "prompt_sum": sum(s["prompt"] for s in send.stats),
        "prompt_max": max((s["prompt"] for s in send.stats), default=0),
        "recomputed": sum(s["prompt_n"] for s in send.stats),
        "cached": sum(s["cache_n"] for s in send.stats),
        "completion": sum(s["completion"] for s in send.stats),
        "trims": agent.memory.trims,
        "notes": len(agent.memory.notes),
        "seconds": round(time.time() - started, 1),
        "reply": reply[-300:],
        "error": error,
        "messages": agent.memory.messages,
    }


def summary(paths: list[str]) -> None:
    rows = [json.loads(l) for p in paths for l in Path(p).read_text().splitlines() if l.strip()]
    keys = ["correct", "turns", "prompt_sum", "prompt_max", "recomputed", "completion", "seconds"]
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["strategy"], []).append(r)
    print(f"{'strategy':<12}{'n':>4}" + "".join(f"{k:>12}" for k in keys))
    for name, rs in by.items():
        avg = {k: sum(float(r[k]) for r in rs) / len(rs) for k in keys}
        print(f"{name:<12}{len(rs):>4}" + "".join(f"{avg[k]:>12.2f}" for k in keys))
    print("\nper task (correct / prompt_sum / recomputed):")
    tasks = sorted({r["task"] for r in rows})
    print(f"{'strategy':<12}" + "".join(f"{t:>26}" for t in tasks))
    for name, rs in by.items():
        cells = []
        for t in tasks:
            tr = [r for r in rs if r["task"] == t]
            if not tr:
                cells.append(f"{'-':>26}")
                continue
            c = sum(r["correct"] for r in tr)
            ps = sum(r["prompt_sum"] for r in tr) / len(tr)
            rc = sum(r["recomputed"] for r in tr) / len(tr)
            cells.append(f"{f'{c}/{len(tr)} {ps:.0f} {rc:.0f}':>26}")
        print(f"{name:<12}" + "".join(cells))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--strategies", default=",".join(STRATEGIES))
    r.add_argument("--tasks", default=",".join(TASKS))
    r.add_argument("--repeats", type=int, default=1)
    r.add_argument("--out", required=True)
    s = sub.add_parser("summary")
    s.add_argument("paths", nargs="+")
    a = ap.parse_args()
    if a.cmd == "summary":
        return summary(a.paths)
    fixture_gen.build()
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    for rep in range(a.repeats):
        for task in a.tasks.split(","):
            for strat in a.strategies.split(","):
                row = run_one(strat, task)
                row["repeat"] = rep
                with out.with_suffix(".transcripts.jsonl").open("a") as f:
                    f.write(json.dumps(row) + "\n")
                del row["messages"]
                with out.open("a") as f:
                    f.write(json.dumps(row) + "\n")
                print(
                    f"[{rep}] {task:<12} {strat:<11} ok={row['correct']!s:<5} {row['reason']:<11} "
                    f"turns={row['turns']:<3} sent={row['prompt_sum']:<7} recomputed={row['recomputed']:<7} "
                    f"{row['seconds']}s",
                    flush=True,
                )


if __name__ == "__main__":
    main()
