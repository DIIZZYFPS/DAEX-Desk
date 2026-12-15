"""One agent, many questions in a row: the history grows until Memory.fit has to trim.

Records every LLM call (tokens sent, cached, recomputed, whether a trim happened) so the
cache cost of trimming is visible turn by turn.

    python long_session.py --strategies baseline,harness --repeats 3 --out results/long.jsonl
"""

import argparse
import json
import re
import time
from pathlib import Path

import bench
import fixture_gen
from harness import Agent, Memory
from tools import read_file_tool, run_command_tool


def refunded_total() -> str:
    rows = (fixture_gen.ROOT / "data/orders.csv").read_text().splitlines()[1:]
    return f"{sum(float(r.split(',')[2]) for r in rows if r.endswith(',refunded')):.2f}"


def questions() -> list[tuple[str, object]]:
    has = bench.has_all
    n = fixture_gen.refunded_count()
    total = refunded_total()
    return [
        (bench.TASKS["log_fatal"][0], has("E4127")),
        (bench.TASKS["combine"][0], lambda t: "3933" in t.replace(",", "")),
        (bench.TASKS["test_fail"][0], has("test_refund_rounding", "19.98", "19.99")),
        (bench.TASKS["docs_owners"][0], bench.TASKS["docs_owners"][1]),
        (bench.TASKS["refunds"][0], lambda t: re.search(rf"\b{n}\b", t) is not None),
        ("Which worker logged the FATAL line in logs/server.log, and at what timestamp?",
         has("worker-5", "10:08:40")),
        ("What error code is on the ERROR line (not the FATAL one) in logs/server.log?", has("E1002")),
        ("How many functions does src/net.py define?", lambda t: re.search(r"\b40\b", t) is not None),
        ("From what you found earlier in this session: what was the name of the failing test, "
         "and the FATAL error code?", has("test_refund_rounding", "E4127")),
        ("Which docs file is owned by Priya Raman?", has("design_3")),
        ("What is the total amount of the refunded orders in data/orders.csv?",
         lambda t: total in t.replace(",", "")),
        ("Summarize every fact you found in this session: the FATAL code, max_connections, "
         "RETRY_LIMIT, the failing test, and the number of refunded orders.",
         lambda t: has("E4127", "437", "test_refund_rounding")(t) and str(n) in t),
    ]


class TrackingSender(bench.Sender):
    """Also notes, per call, whether Memory trimmed just before it."""

    def __init__(self, strategy):
        super().__init__(strategy)
        self.memory = None
        self._trims = 0

    def __call__(self, messages, tools):
        reply = super().__call__(messages, tools)
        trims = self.memory.trims
        self.stats[-1]["trimmed"] = trims > self._trims
        self.stats[-1]["messages"] = len(messages)
        self._trims = trims
        return reply


def run_session(strategy_name: str) -> dict:
    strategy = bench.STRATEGIES.get(strategy_name, bench.STRATEGIES["baseline"])
    send = TrackingSender(strategy)
    tools = [read_file_tool(fixture_gen.ROOT), run_command_tool(fixture_gen.ROOT, approve=lambda c: True)]
    if strategy_name.startswith("harness"):
        budget = int(strategy_name.split("_m")[1]) * 1000 if "_m" in strategy_name else 16_000
        agent = Agent(send=send, tools=tools, max_turns=20, memory=Memory(max_tokens=budget))
    else:
        agent = bench.BenchAgent(strategy, send=send, tools=tools, max_turns=20)
    send.memory = agent.memory
    answers = []
    started = time.time()
    for i, (question, check) in enumerate(questions()):
        first_call = len(send.stats)
        try:
            result = agent.run(question)
            reply, reason = result.reply, result.reason
        except Exception as exc:
            reply, reason = "", f"error: {exc!r}"
        for s in send.stats[first_call:]:
            s["question"] = i
        answers.append({"q": i, "correct": bool(reply) and check(reply), "reason": reason,
                        "reply": reply[-300:]})
        print(f"  {strategy_name:<9} q{i:<2} ok={answers[-1]['correct']!s:<5} {reason:<10} "
              f"calls={len(send.stats) - first_call} trims={agent.memory.trims} "
              f"notes={len(agent.memory.notes)}", flush=True)
    return {"strategy": strategy_name, "answers": answers, "calls": send.stats,
            "trims": agent.memory.trims, "notes": agent.memory.notes,
            "seconds": round(time.time() - started, 1)}


def summary(path: str) -> None:
    rows = [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["strategy"], []).append(r)
    print(f"{'strategy':<10}{'runs':>5}{'correct':>9}{'calls':>7}{'sent':>9}{'cached':>9}"
          f"{'recomp':>9}{'hit%':>6}{'trims':>7}{'trim recomp':>13}{'peak ctx':>10}")
    for name, rs in by.items():
        k = len(rs)
        calls = [c for r in rs for c in r["calls"]]
        sent = sum(c["prompt"] for c in calls)
        cached = sum(c["cache_n"] for c in calls)
        recomp = sum(c["prompt_n"] for c in calls)
        trim_recomp = sum(c["prompt_n"] for c in calls if c.get("trimmed"))
        correct = sum(a["correct"] for r in rs for a in r["answers"])
        total_q = sum(len(r["answers"]) for r in rs)
        print(f"{name:<10}{k:>5}{f'{correct}/{total_q}':>9}{len(calls) / k:>7.1f}{sent / k:>9.0f}"
              f"{cached / k:>9.0f}{recomp / k:>9.0f}{cached / sent:>6.0%}"
              f"{sum(r['trims'] for r in rs) / k:>7.1f}{trim_recomp / k:>13.0f}"
              f"{max(c['prompt'] for c in calls):>10}")
    print("\nwrong answers:")
    for name, rs in by.items():
        for i, r in enumerate(rs):
            for a in r["answers"]:
                if not a["correct"]:
                    print(f"  {name} run{i} q{a['q']} {a['reason']}: {a['reply'][-150:]!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategies", default="baseline,harness")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--out", default="results/long.jsonl")
    ap.add_argument("--summary", action="store_true")
    a = ap.parse_args()
    if a.summary:
        return summary(a.out)
    fixture_gen.build()
    for rep in range(a.repeats):
        for name in a.strategies.split(","):
            print(f"[{rep}] {name}", flush=True)
            row = run_session(name)
            row["repeat"] = rep
            with Path(a.out).open("a") as f:
                f.write(json.dumps(row) + "\n")
    summary(a.out)


if __name__ == "__main__":
    main()
