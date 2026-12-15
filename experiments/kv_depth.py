"""How do cache hits behave as one context grows toward the server's n_ctx?

For each depth (one prompt grown chunk by chunk):
  grow     append a new chunk: prefill speed of new tokens at this depth
  hit x2   same prompt + a few new tokens: cache-hit latency and decode speed
  evict    (some depths) send an unrelated prompt, then the big one again: does it come
           back from the server's RAM prompt cache, and how fast vs recomputing?
While running, samples GPU memory, PCIe traffic (nvidia-smi dmon) and server RSS.

    python kv_depth.py --out results/kv_depth.jsonl
"""

import argparse
import json
import random
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

SERVER = "http://127.0.0.1:8080"
SERVER_PID = None  # found at start


def post(path: str, body: dict, timeout: float = 1800) -> dict:
    req = urllib.request.Request(
        SERVER + path, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def n_tokens(text: str) -> int:
    return len(post("/tokenize", {"content": text})["tokens"])


def chunk_text(rng: random.Random, approx_tokens: int, chars_per_token: float) -> str:
    words = "alpha beta gamma delta cache pool worker queue retry shard token index batch".split()
    lines, size = [], 0
    while size < approx_tokens * chars_per_token:
        line = (
            f"2026-12-{rng.randint(1, 28):02d}T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}Z "
            f"INFO worker-{rng.randint(1, 64)} id={rng.getrandbits(40):010x} "
            f"path=/api/{rng.choice(words)}/{rng.choice(words)} ms={rng.randint(1, 999)}"
        )
        lines.append(line)
        size += len(line) + 1
    return "\n".join(lines) + "\n"


class Sampler:
    """Background nvidia-smi dmon (PCIe MB/s, SM%, mem%) plus memory snapshots."""

    def __init__(self):
        self.rows: list[tuple[float, dict]] = []
        self.proc = subprocess.Popen(
            ["nvidia-smi", "dmon", "-s", "ut", "-d", "1"],
            stdout=subprocess.PIPE, text=True, bufsize=1,
        )
        self.cols: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            parts = line.split()
            if line.startswith("# gpu"):
                self.cols = parts[1:]
            elif parts and not line.startswith("#") and self.cols:
                try:
                    self.rows.append((time.time(), dict(zip(self.cols, map(float, parts)))))
                except ValueError:
                    pass

    def window(self, start: float, end: float) -> dict:
        rows = [r for t, r in self.rows if start <= t <= end + 1]
        if not rows:
            return {}
        return {k: round(sum(r.get(k, 0) for r in rows) / len(rows), 1) for k in ("rxpci", "txpci", "sm", "mem")}

    def stop(self):
        self.proc.terminate()


def snapshot() -> dict:
    gpu = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        capture_output=True, text=True,
    ).stdout.split()[0]
    rss = 0
    if SERVER_PID:
        for line in Path(f"/proc/{SERVER_PID}/status").read_text().splitlines():
            if line.startswith("VmRSS"):
                rss = int(line.split()[1]) // 1024
    avail = 0
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable"):
            avail = int(line.split()[1]) // 1024
    return {"gpu_mib": int(gpu), "server_rss_mib": rss, "mem_available_mib": avail}


def complete(sampler: Sampler, prompt: str, n_predict: int = 48) -> dict:
    start = time.time()
    data = post("/completion", {
        "prompt": prompt, "n_predict": n_predict, "temperature": 0, "cache_prompt": True,
    })
    end = time.time()
    t = data["timings"]
    return {
        "wall_s": round(end - start, 3),
        "cache_n": t.get("cache_n"),
        "prompt_n": t.get("prompt_n"),
        "prompt_ms": round(t.get("prompt_ms", 0), 1),
        "prompt_tps": round(t.get("prompt_per_second", 0), 1),
        "decode_tps": round(t.get("predicted_per_second", 0), 2),
        "decode_ms_per_tok": round(t.get("predicted_per_token_ms", 0), 2),
        "draft_accept": round(t["draft_n_accepted"] / t["draft_n"], 3) if t.get("draft_n") else None,
        **{f"pcie_{k}": v for k, v in sampler.window(start, end).items()},
    }


def main():
    global SERVER_PID
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="results/kv_depth.jsonl")
    ap.add_argument("--chunk", type=int, default=8_000, help="tokens added per step")
    ap.add_argument("--max", type=int, default=126_000, help="stop before this many tokens")
    ap.add_argument("--evict-at", default="16000,32000,64000,96000,120000")
    a = ap.parse_args()

    SERVER_PID = int(subprocess.run(["pgrep", "-f", "llama-server.*--port 8080"],
                                    capture_output=True, text=True).stdout.split()[0])
    with urllib.request.urlopen(SERVER + "/props") as r:
        n_ctx = json.load(r)["default_generation_settings"]["n_ctx"]
    rng = random.Random(11)
    probe = chunk_text(rng, 500, 3.0)
    cpt = len(probe) / n_tokens(probe)
    print(f"server pid {SERVER_PID}, n_ctx {n_ctx}, {cpt:.2f} chars/token", flush=True)

    evict_at = sorted(int(x) for x in a.evict_at.split(","))
    out = Path(a.out)
    sampler = Sampler()
    time.sleep(2)
    base = "Server log dump follows.\n"
    step = 0
    try:
        while True:
            chunk = chunk_text(rng, a.chunk, cpt)
            if n_tokens(base + chunk) + 200 > min(a.max, n_ctx):
                break
            base += chunk
            depth = n_tokens(base)
            row = {"step": step, "depth": depth, **snapshot()}
            row["grow"] = complete(sampler, base)
            row["hit"] = [complete(sampler, base + f"\nQ{step}.{i} summary:") for i in range(2)]
            if evict_at and depth >= evict_at[0]:
                evict_at.pop(0)
                complete(sampler, f"Unrelated short prompt {step}. Say hi.", n_predict=8)
                row["after_evict"] = complete(sampler, base + f"\nR{step} summary:")
            row["after"] = snapshot()
            with out.open("a") as f:
                f.write(json.dumps(row) + "\n")
            g, h = row["grow"], row["hit"][1]
            ev = row.get("after_evict")
            print(
                f"depth {depth:>6}  grow {g['prompt_n']:>5} new @ {g['prompt_tps']:>6} t/s | "
                f"hit cache_n {h['cache_n']:>6} new {h['prompt_n']:>4} in {h['prompt_ms']:>7} ms, "
                f"decode {h['decode_tps']:>5} t/s | gpu {row['gpu_mib']} MiB rss {row['server_rss_mib']} MiB"
                + (f" | evict->back cache_n {ev['cache_n']} new {ev['prompt_n']} in {ev['wall_s']} s" if ev else ""),
                flush=True,
            )
            step += 1
    finally:
        sampler.stop()


if __name__ == "__main__":
    main()
