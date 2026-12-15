"""Build a deterministic fake project whose files are large enough to force trimming."""

import random
import shutil
from pathlib import Path

ROOT = Path(__file__).parent / "fixture"
WORDS = "alpha beta gamma delta cache pool worker queue retry shard token index batch".split()


def build(root: Path = ROOT) -> None:
    rng = random.Random(7)
    shutil.rmtree(root, ignore_errors=True)
    for d in ("logs", "config", "src", "docs", "tests", "data"):
        (root / d).mkdir(parents=True)

    # ~48k chars; the FATAL line is ~41k chars in, a decoy ERROR earlier.
    lines = []
    for i in range(600):
        t = f"2026-12-01T10:{i // 60:02d}:{i % 60:02d}Z"
        if i == 140:
            lines.append(f"{t} ERROR worker-2 upstream timeout code=E1002 retrying")
        elif i == 520:
            lines.append(f"{t} FATAL worker-5 db-pool exhausted code=E4127 shutting down")
        else:
            path = "/api/" + rng.choice(WORDS) + "/" + rng.choice(WORDS)
            lines.append(
                f"{t} INFO worker-{rng.randint(1, 8)} request id={rng.getrandbits(40):010x} "
                f"path={path} status=200 ms={rng.randint(3, 400)}"
            )
    (root / "logs/server.log").write_text("\n".join(lines) + "\n")

    # ~5k chars of ini, the asked key in the middle.
    ini = []
    for s in range(12):
        name = "pool" if s == 6 else f"{rng.choice(WORDS)}_{s}"
        ini.append(f"[{name}]")
        for k in range(10):
            if s == 6 and k == 4:
                ini.append("max_connections = 437")
            else:
                ini.append(f"{rng.choice(WORDS)}_{k} = {rng.randint(1, 999)}")
        ini.append("")
    (root / "config/settings.ini").write_text("\n".join(ini))

    # ~12k chars of python, the constant past the 8000-char cap.
    funcs = []
    for i in range(40):
        if i == 28:
            funcs.append("RETRY_LIMIT = 9  # attempts before giving up\n")
        a, b = rng.sample(WORDS, 2)
        funcs.append(
            f"def {a}_{b}_{i}(value, limit={rng.randint(2, 50)}):\n"
            f'    """Return {a} adjusted by {b}."""\n'
            f"    result = value * {rng.randint(2, 9)} + limit\n"
            f"    return result if result < limit * 3 else limit\n"
        )
    (root / "src/net.py").write_text("\n".join(funcs))

    # 6 docs ~4.5k chars each, owner given at the very bottom.
    owners = ["Mira Okafor", "Tobias Lund", "Priya Raman", "Sven Halvorsen", "Ana Castillo", "Kenji Mori"]
    for i, owner in enumerate(owners):
        body = []
        for _ in range(45):
            body.append(" ".join(rng.choice(WORDS) for _ in range(14)) + ".")
        body.append(f"\n---\nowner: {owner}\n")
        (root / f"docs/design_{i + 1}.md").write_text(f"# Design {i + 1}\n\n" + "\n".join(body))

    # Test script: ~16k chars of PASS lines, one FAIL near the end.
    script = ["#!/bin/sh"]
    for i in range(400):
        if i == 371:
            script.append("echo 'FAIL test_refund_rounding: expected 19.99 got 19.98'")
        else:
            script.append(f"echo 'PASS test_{rng.choice(WORDS)}_{i:03d} (0.0{rng.randint(1, 9)}s)'")
    script.append("echo '1 failed, 399 passed'")
    (root / "tests/run.sh").write_text("\n".join(script) + "\n")
    (root / "tests/run.sh").chmod(0o755)

    # ~24k chars of csv; the count of refunded rows is the answer.
    rows = ["id,customer,amount,status"]
    for i in range(800):
        status = rng.choices(["paid", "refunded", "pending"], [80, 7, 13])[0]
        rows.append(f"{i + 1},cust{rng.randint(1, 90):03d},{rng.randint(100, 9999) / 100},{status}")
    (root / "data/orders.csv").write_text("\n".join(rows) + "\n")


def refunded_count(root: Path = ROOT) -> int:
    return sum(1 for r in (root / "data/orders.csv").read_text().splitlines() if r.endswith(",refunded"))


if __name__ == "__main__":
    build()
    print("refunded:", refunded_count())
