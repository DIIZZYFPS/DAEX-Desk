"""What context_bench.py measured, as a table. All token counts are the model server's own.

A compaction is counted from outside, the same for every harness: the conversation's next prompt is
more than 5,000 tokens smaller than the one before it. Shortening old results by a little each step is
not one. Where a harness reports its own (DAEX, Claude Code) the two counts agree to within one."""

import json
import statistics
from pathlib import Path

from context_bench import right


def main_calls(run: dict) -> list[dict]:
    """The conversation itself: requests with the tools it started with, that were answered."""
    ok = [c for c in run["calls"] if c["status"] == 200 and c["prompt"]]
    tools = max((c["tools"] for c in ok), default=0)
    return [c for c in ok if c["tools"] >= tools * 0.6]


def compactions(run: dict, drop: int = 5_000) -> int:
    sizes = [c["prompt"] for c in main_calls(run)]
    return sum(a - b > drop for a, b in zip(sizes, sizes[1:]))


def measure(run: dict) -> dict:
    ok = [c for c in run["calls"] if c["status"] == 200 and c["prompt"]]
    talk = main_calls(run)
    ctx = run["n_ctx"]
    sent = sum(c["prompt"] for c in ok)
    cached = sum(c["cached"] for c in ok)
    for a in run["answers"]:
        a["ok"] = a["ok"] or right(a["reply"], a["want"])  # marked again: the first marking missed accents
    per = {i: 0 for i in range(run["asked"])}
    for c in ok:
        per[c["question"]] += 1
    score = {k: [a["ok"] for a in run["answers"] if a["kind"] == k] for k in ("recall", "detail")}
    score["read"] = [a["ok"] for a in run["answers"] if a.get("fresh", a["kind"] == "read")]
    return {
        "fixed": max((c["fixed_tokens"] for c in talk), default=0),
        "peak": max((c["prompt"] for c in ok), default=0) / ctx,
        "mean": statistics.mean(c["prompt"] for c in talk) / ctx if talk else 0,
        "over50": sum(c["prompt"] > ctx / 2 for c in talk) / max(1, len(talk)),
        "over75": sum(c["prompt"] > ctx * 0.75 for c in talk) / max(1, len(talk)),
        "compactions": compactions(run),
        "calls": len(ok), "sent": sent, "cached": cached, "new": sent - cached, "out": sum(c["out"] for c in ok),
        "seconds": sum(c["seconds"] for c in run["calls"]),
        "unread": sum(a.get("fresh", a["kind"] == "read") and per[a["q"]] < 2 for a in run["answers"]),  # answered with no tool call
        "weighted": sent - cached + cached / 10,
        "errors": sum(c["status"] != 200 for c in run["calls"]), "foreign": sum(c["foreign"] for c in run["calls"]),
        **{k: sum(v) for k, v in score.items()}, **{k + "_of": len(v) for k, v in score.items()},
    }


ROWS = [("instructions + tools, tokens", "fixed", "{:,.0f}"), ("context, average full", "mean", "{:.0%}"), ("context, fullest", "peak", "{:.0%}"),
        ("requests over half full", "over50", "{:.0%}"), ("requests over 3/4 full", "over75", "{:.0%}"),
        ("compactions per session", "compactions", "{:.1f}"), ("model calls", "calls", "{:.0f}"), ("tokens sent", "sent", "{:,.0f}"),
        ("  of them from the cache", "cached", "{:,.0f}"), ("  of them newly read", "new", "{:,.0f}"), ("input at cache = 1/10 price", "weighted", "{:,.0f}"), ("tokens written", "out", "{:,.0f}"),
        ("model time, minutes", "minutes", "{:.1f}"), ("files answered unopened", "unread", "{:.1f}"), ("failed requests", "errors", "{:.1f}"), ("others' requests", "foreign", "{:.1f}")]


def summary(path: Path) -> None:
    runs = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    for kind in sorted({r.get("set", "same") for r in runs}, reverse=True):
        print(f"===== questions: {kind}")
        table([r for r in runs if r.get("set", "same") == kind])


def table(runs: list[dict]) -> None:
    arms: dict[str, list[dict]] = {}
    for run in runs:
        arms.setdefault(run["arm"], []).append({**measure(run), "asked": run["asked"], "done": len(run["answers"])})
    width = 17
    print(f"window {runs[0]['n_ctx']:,} tokens, {runs[0]['asked']} questions\n")
    print(f"{'':<31}" + "".join(f"{a:>{width}}" for a in arms))
    print(f"{'sessions':<31}" + "".join(f"{len(v):>{width}}" for v in arms.values()))
    for kind, label in (("read", "right: needs a file"), ("recall", "right: recall, was answered"), ("detail", "right: recall, only read")):
        print(f"{label:<31}" + "".join(f"{str(sum(m[kind] for m in v)) + '/' + str(sum(m[kind + '_of'] for m in v)):>{width}}" for v in arms.values()))
    for label, key, form in ROWS:
        cells = []
        for v in arms.values():
            xs = [m["seconds"] / 60 if key == "minutes" else m[key] for m in v]
            cells.append(form.format(max(xs) if key == "peak" else statistics.mean(xs)))
        print(f"{label:<31}" + "".join(f"{c:>{width}}" for c in cells))
    print("\ntokens sent, each session: " + "; ".join(f"{a} " + ", ".join(f"{m['sent'] / 1e6:.2f}M" for m in v) for a, v in arms.items()))
    print("\nreported by the harness itself:")
    for run in runs:
        said: dict[str, int] = {}
        for n in run["notes"]:
            if "recalled" not in n:
                said[n[:90]] = said.get(n[:90], 0) + 1
        print(f"  {run['arm']} #{run.get('repeat', 0)}: " + ("; ".join(f"{n}x {k}" for k, n in said.items()) or "nothing"))
    print("\nwrong answers:")
    for run in runs:
        for a in run["answers"]:
            if not a["ok"]:
                print(f"  {run['arm']} #{run.get('repeat', 0)} q{a['q']} {a['kind']}: wanted {a['want']}, got {a['reply'][-160:]!r}")
