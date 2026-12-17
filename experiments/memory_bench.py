"""Does the conversation hold up when the window cannot? Deep trims, then a new session.

Phase 1 asks long_session.py's 12 questions on one agent, at a budget small enough that
trims drop earlier answers too (THESIS.md 6: the failure the store is for). Phase 2 asks
about what phase 1 found, with no file tools, so an answer can only come from memory:

    window            the harness without a store; phase 2 continues the same window, as a
                      restarted worker does today (the most generous case for it)
    store_extractive  with the store; trimmed turns kept as their questions and answers
    store_summary     with the store; the model summarises the window before a trim
    *_vec             with the embedder on :8090 as well (vector search, RRF with keywords)

The store strategies answer phase 2 from a new session of the same conversation: an empty
window, only what the store holds (as a second surface, or a new worker, would).

    python memory_bench.py run --strategies window,store_extractive,store_summary \\
        --budget 4000 --repeats 2 --out results/memory_x.jsonl
    python memory_bench.py summary results/memory_x.jsonl
    python memory_bench.py run --endpoint http://127.0.0.1:8081/v1 ...   # another model
"""

import argparse
import json
import re
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import bench  # noqa: E402
import fixture_gen  # noqa: E402
import long_session  # noqa: E402
from harness import Agent, Memory, page_chars  # noqa: E402
from memory_store import Store  # noqa: E402
from tools import read_file_tool, run_command_tool  # noqa: E402

SUMMARY_ASK = "The older turns"
EMBEDDER = "http://127.0.0.1:8090/v1"


def recall_questions() -> list[tuple[str, object]]:
    has = bench.has_all
    n = fixture_gen.refunded_count()
    lead = "Answer from what we found earlier in this conversation; you cannot open files now. "
    return [
        (lead + "Which worker logged the FATAL line in logs/server.log, and at what timestamp?",
         has("worker-5", "10:08:40")),
        (lead + "What was the name of the failing test?", has("test_refund_rounding")),
        (lead + "Which docs file is owned by Priya Raman?", has("design_3")),
        (lead + "How many functions does src/net.py define?",
         lambda t: re.search(r"\b40\b", t) is not None),
        (lead + "What error code was on the FATAL line, and how many orders were refunded?",
         lambda t: has("E4127")(t) and re.search(rf"\b{n}\b", t) is not None),
        (lead + "What was max_connections?", has("437")),
    ]


# The phase 1 questions that find what each recall question asks about. Recall is only fair to
# judge where they were answered: no memory brings back what was never found.
SOURCES = {0: [5], 1: [2], 2: [9], 3: [7], 4: [0, 4], 5: [1]}


def found_recall(run: dict) -> tuple[int, int]:
    """Recall answers correct, out of those whose facts phase 1 found."""
    found = {a["q"] for a in run["answers"] if a["phase"] == 1 and a["correct"]}
    fair = [a for a in run["answers"]
            if a["phase"] == 2 and all(q in found for q in SOURCES[a["q"]])]
    return sum(a["correct"] for a in fair), len(fair)


class Sender(bench.Sender):
    """Also notes each call's phase, time, and whether it was a summary request or a trim."""

    def __init__(self, endpoint: str):
        super().__init__(bench.STRATEGIES["baseline"])
        self.endpoint = endpoint
        self.memory: Memory | None = None
        self.phase = 1
        self._trims = 0

    def __call__(self, messages, tools):
        bench.ENDPOINT = self.endpoint
        started = time.time()
        reply = super().__call__(messages, tools)
        trims = self.memory.trims if self.memory else 0
        self.stats[-1].update(
            phase=self.phase, seconds=round(time.time() - started, 2),
            summary=str(messages[-1].get("content", "")).startswith(SUMMARY_ASK),
            trimmed=trims > self._trims)
        self._trims = trims
        return reply


def make_agent(send: Sender, budget: int, archive=None, compaction=None, tools=True) -> Agent:
    memory = Memory(max_tokens=budget, archive=archive, compaction=compaction)
    toolset = []
    if tools:
        toolset = [read_file_tool(fixture_gen.ROOT, page=page_chars(budget)),
                   run_command_tool(fixture_gen.ROOT, approve=lambda c: True)]
    send.memory = memory
    return Agent(send=send, tools=toolset, max_turns=20, memory=memory)


# Small models write non-breaking hyphens and narrow spaces ("Worker‑5", "10:08:40\u202fZ").
PLAIN = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
                       "\u00a0": " ", "\u202f": " ", "\u2009": " "})


def plain(text: str) -> str:
    return text.translate(PLAIN)


def ask(agent: Agent, send: Sender, phase: int, i: int, question: str, check) -> dict:
    first = len(send.stats)
    try:
        result = agent.run(question)
        reply, reason = result.reply, result.reason
    except Exception as exc:
        reply, reason = "", f"error: {exc!r}"
    for s in send.stats[first:]:
        s["question"] = i
    answer = {"phase": phase, "q": i, "correct": bool(reply) and check(plain(reply)), "reason": reason,
              "reply": reply[-300:]}
    print(f"    p{phase} q{i:<2} ok={answer['correct']!s:<5} {reason:<10} "
          f"calls={len(send.stats) - first} trims={agent.memory.trims}", flush=True)
    return answer


def run_session(strategy: str, budget: int, endpoint: str, db: Path) -> dict:
    send = Sender(endpoint)
    embedder = EMBEDDER if strategy.endswith("_vec") else None
    store = Store(db, embedder) if strategy.startswith("store") else None
    compaction = strategy.removeprefix("store_").removesuffix("_vec") if store else None
    conversation = f"c_{time.time_ns()}"
    archive = store.conversation(conversation, "s_phase1", "text") if store else None
    agent = make_agent(send, budget, archive, compaction)
    started = time.time()
    answers = [ask(agent, send, 1, i, q, check)
               for i, (q, check) in enumerate(long_session.questions())]
    trims1 = agent.memory.trims

    send.phase = 2
    if store:
        store.wait_for_embeddings()  # a new session of the same conversation: nothing but the store
        agent = make_agent(send, budget, store.conversation(conversation, "s_phase2", "text"),
                           compaction, tools=False)
    else:  # the same window, without the file tools
        agent.tools = {k: v for k, v in agent.tools.items() if k == "save_note"}
    answers += [ask(agent, send, 2, i, q, check)
                for i, (q, check) in enumerate(recall_questions())]
    if store:
        store.close()
    return {"strategy": strategy, "budget": budget, "endpoint": endpoint, "answers": answers,
            "calls": send.stats, "trims": trims1, "seconds": round(time.time() - started, 1)}


def summary(path: str) -> None:
    rows = [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["strategy"], r["budget"], r["endpoint"]), []).append(r)
    print(f"{'strategy':<18}{'budget':>7}{'runs':>5}{'phase 1':>9}{'phase 2':>9}{'of found':>9}{'sent':>8}"
          f"{'recomp':>8}{'trims':>7}{'sum. calls':>11}{'sum. s':>8}{'trim s':>8}{'s/session':>10}")
    for (name, budget, endpoint), rs in groups.items():
        k = len(rs)
        calls = [c for r in rs for c in r["calls"]]

        def score(phase):
            got = [a["correct"] for r in rs for a in r["answers"] if a["phase"] == phase]
            return f"{sum(got)}/{len(got)}"

        summaries = [c for c in calls if c.get("summary")]
        fair = [found_recall(r) for r in rs]
        of_found = f"{sum(f[0] for f in fair)}/{sum(f[1] for f in fair)}"
        print(f"{name:<18}{budget:>7}{k:>5}{score(1):>9}{score(2):>9}{of_found:>9}"
              f"{sum(c['prompt'] for c in calls) / k:>8.0f}{sum(c['prompt_n'] for c in calls) / k:>8.0f}"
              f"{sum(r['trims'] for r in rs) / k:>7.1f}{len(summaries) / k:>11.1f}"
              f"{sum(c['seconds'] for c in summaries) / k:>8.1f}"
              f"{sum(c['seconds'] for c in calls if c.get('trimmed')) / k:>8.1f}"
              f"{sum(r['seconds'] for r in rs) / k:>10.0f}")
        print(f"  {endpoint}")
    print("\nwrong answers:")
    for (name, budget, _), rs in groups.items():
        for i, r in enumerate(rs):
            for a in r["answers"]:
                if not a["correct"]:
                    print(f"  {name}@{budget} run{i} p{a['phase']} q{a['q']} {a['reason']}: "
                          f"{a['reply'][-140:]!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--strategies", default="window,store_extractive,store_summary")
    run.add_argument("--budget", type=int, default=4_000)
    run.add_argument("--repeats", type=int, default=2)
    run.add_argument("--endpoint", default="http://127.0.0.1:8080/v1")
    run.add_argument("--out", default="results/memory.jsonl")
    show = sub.add_parser("summary")
    show.add_argument("path")
    a = ap.parse_args()
    if a.cmd == "summary":
        return summary(a.path)
    fixture_gen.build()
    endpoint = a.endpoint.rstrip("/") + "/chat/completions"
    with tempfile.TemporaryDirectory() as tmp:
        for rep in range(a.repeats):
            for name in a.strategies.split(","):
                print(f"[{rep}] {name} @ {a.budget}", flush=True)
                row = run_session(name, a.budget, endpoint, Path(tmp) / f"{name}_{rep}.db")
                row["repeat"] = rep
                with (HERE / a.out).open("a") as f:
                    f.write(json.dumps(row) + "\n")
    summary(str(HERE / a.out))


if __name__ == "__main__":
    main()
