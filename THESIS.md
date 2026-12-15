# Cutting tool-output bloat in a local agent harness

*DAEX-Desk experiments, 14–15 December 2026. Local model: Qwen4-35B-A3B on llama.cpp.*

## Thesis

Most of the context an agent harness sends goes to tool output, and how that output is cut matters
more than how much is cut. Keeping only the start of a long result makes the model call the tool
again to find what was cut, so the "cheap" cut sends more tokens than no cut at all. Keeping the
start *and* the end of each result, telling the model exactly where the omitted part is, and
stubbing results once the model has moved on sent **52% fewer prompt tokens** and needed **60% fewer
recomputed tokens** than the original harness, with no lost answers. In long sessions, the
history trim must drop tool work before the model's own earlier answers, or the agent forgets what
it found. On this hardware the KV cache does not slow down as it fills: the cost that matters is
cache misses, not context depth.

## 1. Setup

| Part | Value |
|---|---|
| GPU / CPU / RAM | RTX 4080 SUPER 16 GB, Ryzen 9 7900X3D, 61 GB |
| Model | Qwen4-35B-A3B UD-Q4_K_XL (~36 GB): part of it runs from system RAM via `--fit-target 4600` |
| Server | llama.cpp `llama-server`, 1 slot, `--ctx-size 131072`, KV cache q4_0, flash attention, MTP draft (n-max 2), RAM prompt cache 8 GB (default) |
| Chat template | keeps earlier turns' reasoning in the prompt (`preserve_thinking` defaults to true) |
| Harness | `harness.py` (`Agent`, `Memory`), tools from `tools.py` (`read_file`, `run_command`) |

**Original harness** (`.backup/harness.v3.py`): tool output cut to its first 8,000 characters; a
16k-token memory budget, trimmed only when a request passes 80% of it (shorten old results, then
delete old turns from the oldest, then cut unread results); a `save_note` tool whose notes survive
trimming.

## 2. Method

`experiments/fixture_gen.py` builds a fake project whose files are made to overflow the cap: a
58 KB log with its FATAL line about 50k characters in, a test script whose one failing test prints
about 10k characters in, six documents with the asked field at the very bottom, a CSV to count
from, and an ini and a Python file whose values must be combined.

`experiments/bench.py` runs the real `Agent` on each task with a set of **strategies**, each a
change to the harness. For every LLM call it records the server's own numbers:

- **sent**: prompt tokens in the request (context size; what an API would bill),
- **cached**: tokens served from the KV cache (`timings.cache_n`),
- **recomputed**: tokens the server had to process (`timings.prompt_n`): new content plus
  anything a change to earlier messages invalidated.

Recomputed tokens are the local cost (prefill runs at about 1,000 tok/s here, so about 1 s per 1k).
An answer is correct when it contains every expected value. Temperature 0.6; tasks and strategies
interleaved so drift hits them equally.

### Strategies

| Name | Change |
|---|---|
| `baseline` | the original harness |
| `unbounded` | no cap, 120k budget (reference) |
| `noreason` | never send earlier turns' reasoning back |
| `headtail3k` | keep start and end (2:1) of 3,000 chars, with the exact offset to read the middle |
| `eager2` | stub a tool result once 2 assistant turns have followed it |
| `combo` | `headtail3k` + `noreason` + `eager2` |
| `ht_eager`, `ht1500_eager`, `ht6000_eager` | start+end at 3,000 / 1,500 / 6,000 chars, plus `eager2` |
| `spill1500`, `spill3000` | as above, and save cut command output to a file the model can read |
| `*_m6`, `*_m5`, `*_m4` | the same with a 6k / 5k / 4k-token memory budget |

## 3. Experiments and findings

### 3.1 Round 1: which ideas matter (5 tasks × 3 runs)

| Strategy | Correct | Sent | Recomputed |
|---|---|---|---|
| baseline | 100% | 13.1k | 3.9k |
| unbounded | 100% | 6.9k | 4.2k |
| noreason | 87% | 15.1k | 3.4k |
| headtail3k | 100% | 5.8k | 1.5k |
| eager2 | 100% | 6.2k | 2.7k |
| combo | 100% | 3.9k | 1.5k |

- **A start-only cut is the main source of bloat.** On the test-script task the baseline sent 39k
  tokens: the failure was past the cut, so the model re-ran the script page by page. The capped
  baseline sent more than `unbounded`.
- **Start+end with an exact offset fixes it**: 9.9k on that task, 3.3k in `combo`.
- **Dropping earlier reasoning** saved nothing and was the only strategy to fail (2 of 3 runs on one
  task, see 3.2).
- **The memory budget never triggered**: the model searches with `grep` instead of reading whole
  files, so only the cap at arrival mattered.

### 3.2 Round 2: separating the effects (5 tasks × 3 runs, all 120 runs correct)

| Strategy | Sent | Recomputed |
|---|---|---|
| baseline | 7.8k | 3.1k |
| headtail3k | 5.6k | 2.2k |
| ht_eager | 4.6k | 1.9k |
| combo | 4.6k | 1.5k |
| ht1500_eager | 4.1k | 1.5k |
| ht6000_eager | 5.6k | 2.7k |
| baseline_m6 | 5.7k | 3.1k |
| ht_eager_m6 | 4.9k | 2.3k |

- `combo` and `ht_eager` sent the same, so **reasoning is not where the bloat is** (about 450
  completion tokens per run). Its round-1 failures came from ambiguous task wording ("owner" read as
  the Unix file owner), which was fixed. `noreason` was dropped anyway: no gain.
- **Smaller caps are better**: 1,500 < 3,000 < 6,000 characters, with no lost answers.
- A 6k budget made trimming fire in 10 runs, with no wrong answers.
- **Runs vary a lot**: baseline on the test-script task cost 39k in round 1 and 18k in round 2,
  depending on whether the model happened to use `grep`.

### 3.3 Round 3: spilling output to a file, and a multi-part task (6 tasks × 4 runs, all correct)

| Strategy | Sent | Recomputed | Sent on `incident` |
|---|---|---|---|
| baseline | 11.9k | 5.7k | 27.6k |
| ht_eager | 5.9k | 2.7k | 14.5k |
| ht1500_eager | 4.7k | 1.9k | 10.2k |
| spill1500 | 4.4k | 1.7k | 10.2k |
| spill3000 | 6.1k | 2.7k | 14.1k |

The saved messages show the model **almost never reads a spill file**: it re-runs with `| tail`,
`| grep` or `> /tmp/out.txt` instead. Spilling adds safety for commands with side effects but no
measurable savings, so it was left out.

### 3.4 The change, ported into `harness.py` and checked (6 tasks × 4 runs)

| | Original | New harness |
|---|---|---|
| Correct | 24/24 | 24/24 |
| Sent | 9,683 | 4,606 (−52%) |
| Cached | 5,247 | 2,836 |
| Recomputed | 4,436 | 1,770 (−60%) |
| Cache hit rate | 54% | 62% |
| Wall time | 11.6 s | 8.9 s |

Stubbing edits messages the server has already cached, yet recomputation fell, for three reasons:
most recomputation is new tool output, which is now capped at 1,500 characters; a stub two turns
back only invalidates the last two turns; and the model wastes fewer turns re-running commands.

### 3.5 Long sessions: 12 questions on one agent

`experiments/long_session.py` asks 12 questions in a row on one `Agent`, so history accumulates.
Two questions test recall of earlier findings ("what was the failing test you found earlier?").

**16k budget (3 sessions each):** no trim fired in either harness (peaks 10.9k and 4.1k).

| Per session | Original | New |
|---|---|---|
| Correct | 36/36 | 36/36 |
| Sent | 192k | 54k (−72%) |
| Recomputed | 7.7k | 5.3k (−31%) |
| Cache hit rate | 96% | 90% |

A harness that never edits history caches almost perfectly but sends everything each time. If
cached tokens are billed at about a tenth of the normal rate, as many APIs do, that comes to about
26k vs 10k tokens per session.

**5k budget, forcing the trim:** the new harness failed both recall questions in one session (34/36).
Two causes, both found in the saved messages:

1. **The trim deleted the model's own earlier answers.** Old results were already stubs, so the
   first trim step freed nothing and the trim went straight to deleting whole turns, oldest first,
   questions and answers included.
2. **The model then distrusted the answers it still had.** The system prompt said never to state a
   value not visible in a result or note; with the tool calls gone, the model called its own
   earlier table "unreliable".

**Fix:** `Memory.fit` deletes tool work (a tool call and its results) before any earlier question or
answer, and the system prompt counts the model's own earlier answers as reliable. With the
deletion order fixed but the old prompt, a 5k rerun still failed the same way in its one session
that trimmed (58/60). With the new prompt too:

**4k budget, both fixes (4 sessions each; the baseline shares the new deletion order and prompt):**

| Per session | Baseline (8k start-only cut) | New |
|---|---|---|
| Correct | 47/48 | 48/48 |
| Trims | 5.8 | 1.2 |
| Recomputed | 15.9k | 7.1k |
| Recomputed on trimming calls | 8.9k | 2.0k |
| Cache hit rate | 76% | 87% |

A trim deletes messages near the start of the prompt, so the server recomputes almost all of it
(about 2k tokens per trim here). Smaller results mean far fewer trims, which is where the cache
advantage comes from. A rerun of the short tasks after the prompt change: 18/18 correct, same cost.

### 3.6 Does the KV cache slow down as it fills?

Hypothesis: as the context approaches the limit, cache hits slow down because the KV cache
overflows VRAM and has to move between VRAM and system RAM. `experiments/kv_depth.py` grew one
prompt in 8k-token steps to about 120k, measuring at each depth a cache hit (4 new tokens), the
prefill of the new 8k tokens, decoding, GPU memory, server memory, and PCIe traffic. At 16k, 40k,
72k and 104k it also evicted the prompt with an unrelated one and sent it again.

| Depth | Cache hit | Prefill | Decode | GPU memory | Server RSS |
|---|---|---|---|---|---|
| 24k | 57 ms | 1,092 tok/s | 58 tok/s | 11,836 MiB | 28.7 GB |
| 64k | 66 ms | 1,068 tok/s | 60 tok/s | 11,836 MiB | 29.0 GB |
| 120k | 76 ms | 1,015 tok/s | 52 tok/s | 11,836 MiB | 29.0 GB |

**The hypothesis does not hold on this setup.**

- GPU memory never changed: `--fit` reserves the KV cache for the full 131k context in VRAM at
  startup, so nothing overflows as it fills.
- The cache is small: a saved 104k-token prompt was at most about 635 MiB, since the model has few
  full-attention layers and the cache is stored at 4 bits.
- PCIe traffic did not grow with depth: about 200 MB/s while decoding, 17–20 GB/s while prefilling.
  The latter is model weights from the part of the model in system RAM, the same at every depth.
- A prompt evicted to the server's RAM prompt cache came back in 0.84–1.1 s at every depth, against
  about 100 s to recompute 104k tokens.
- What does grow is ordinary attention cost: about 0.2 ms more per 1k tokens of context for a cache
  hit, and 7% slower prefill from 24k to 120k.

The first cache hit right after a generation took 125–160 ms, against 53–76 ms for a second hit.
The difference is probably the server rolling back the generated tokens; it was not investigated.

**Consequence:** at 1,000 tok/s, each 1k tokens of cache miss costs about a second, while a full hit
at 120k costs 76 ms. A long context that stays cached is nearly free on this machine; a harness
should minimise recomputed tokens, not context length for its own sake.

## 4. What changed in `harness.py`

| Change | Where |
|---|---|
| Tool output cut to 1,500 characters, start (2/3) and end (1/3) kept | `MAX_TOOL_OUTPUT_CHARS`, `HEAD_SHARE`, `truncate()` |
| The notice gives the exact offset to read next for tools with an `offset` argument, and says to narrow the command (`grep`, `head`, `tail`, `sed`) for others | `truncate()` |
| A tool result is stubbed once 2 assistant turns have followed it | `STUB_AFTER_TURNS`, `Memory._stub_used()` |
| The history trim deletes tool work before earlier questions and answers | `Memory.fit()`, `_is_tool_work()` |
| The system prompt counts the model's own earlier answers as reliable | `SYSTEM_PROMPT` |
| The hint on cut unread results no longer gives a wrong offset | `Memory._cut_unread()` |

## 5. Rejected ideas

| Idea | Why |
|---|---|
| Not sending earlier reasoning back | no savings; reasoning was not the bloat |
| Caps of 3,000 or 6,000 characters | more tokens than 1,500, no accuracy gain |
| Spilling cut command output to a file | the model almost never read it |
| A start-only cut of any size | it hides end-of-output errors and causes re-runs |

## 6. Limits of this work

- **Small samples on one model**: 3–5 runs per setting, and turn counts vary a lot between runs.
- **Synthetic tasks**: a made-up project and short sessions (about 3 turns per task, 25 calls per
  long session); real work may read differently.
- **The model rarely uses `save_note`** (it saved notes in 2 of 25 long sessions), so recall depends
  on earlier answers surviving the trim. A session long enough to drop those too would lose facts.
- **Warm cache**: the system prompt and tool definitions were already cached at the start of each
  run, which raises hit rates for every strategy alike.
- **The KV test** used one slot and sequential requests, and stopped at about 120k; other clients
  also use this server.

## 7. Next steps

1. Make recall survive deep trims: have the harness replace a dropped stretch of turns with a short
   summary of what was found, or prompt the model harder to use `save_note`.
2. Wire the harness up: nothing in the project creates an `Agent` yet, and `test.py` (the server
   client) cannot be passed to it directly. Wrap it:
   `lambda messages, tools: send_prompt(messages, tools=tools)`.
3. Re-run the benchmark on real tasks from this project, and on a second model.

## Appendix: reproducing

```sh
cd experiments
python bench.py run --strategies baseline,harness --repeats 4 --out results/x.jsonl
python bench.py summary results/x.jsonl
python long_session.py --strategies baseline,harness --repeats 3 --out results/long_x.jsonl
python long_session.py --summary --out results/long_x.jsonl
python kv_depth.py --out results/kv_x.jsonl
```

`bench.py run` regenerates `experiments/fixture/` each time. The `harness` strategy runs the current
`harness.Agent` unmodified; the others are subclasses in `bench.py`.

| Results file | Section |
|---|---|
| `results/round1.jsonl` | 3.1 |
| `results/round2.jsonl` | 3.2 |
| `results/round3.jsonl` | 3.3 |
| `results/validate.jsonl`, `results/validate2.jsonl` | 3.4, 3.5 |
| `results/long.jsonl`, `long_m5.jsonl`, `long_m5_fix.jsonl`, `long_m4.jsonl` | 3.5 |
| `results/kv_depth.jsonl` | 3.6 |
| `results/*.transcripts.jsonl` | every message of each run, for rounds 2–3 and the checks |
