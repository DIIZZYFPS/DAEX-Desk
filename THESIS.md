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

Reading a whole document is the exception to cutting early. The same cut and stubbing made the
model re-read stubbed pages until it ran out of turns (11/18 correct). Serving files in 8,000-char
pages, kept while the model pages through the file, answered **18/18 with 73% fewer tokens sent and
86% fewer recomputed**. The price is about 2k more recomputed tokens per single-fact lookup.
Retrieving only the chunks relevant to a goal works for lookups (hybrid keyword and vector search
put the answer in the top 5 for 26 of 29 goals) but not for whole-document questions, and needs an
index this project does not have yet.

## 1. Setup

| Part | Value |
|---|---|
| GPU / CPU / RAM | RTX 4080 SUPER 16 GB, Ryzen 9 7900X3D, 61 GB |
| Model | Qwen4-35B-A3B UD-Q4_K_XL (~36 GB): part of it runs from system RAM via `--fit-target 4600` |
| Server | llama.cpp `llama-server`, 1 slot, `--ctx-size 131072`, KV cache q4_0, flash attention, MTP draft (n-max 2), RAM prompt cache 8 GB (default) |
| Chat template | keeps earlier turns' reasoning in the prompt (`preserve_thinking` defaults to true) |
| Harness | `harness.py` (`Agent`, `Memory`), tools from `tools.py` (`read_file`, `run_command`; `daex.py` uses `list_dir`, `find_files`, `search` and `read_file`) |
| Embedder (3.10 only) | Qwen3-Embedding-0.6B Q8 on a second `llama-server` (:8090), CPU only, 4 threads |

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

### 3.7 Reading whole documents (6 tasks × 3 runs)

Asked "tell me the argument of THESIS.md", the harness from 3.4 gave no answer in one of three
tries and a confident answer with wrong numbers in another. The 1,500-char cut shows 1,000 new
characters per read plus the same file ending every time, and each page is stubbed two turns later,
while the model still needs it to summarise. It re-read pages until it ran out of turns.

`experiments/doc_read.py` asks six questions about five long files, frozen in
`experiments/doc_corpus/` (this thesis and `harness.py` as they were then, and three Icarus ADRs of
11–20k chars). Five need facts from across a whole file; one (`adr3_needle`) is a single lookup.
An answer is correct when it contains every expected fact; the `thesis_argument` task also fails an
answer that calls eager stubbing rejected, the error seen above. Each variant changes one thing:

| Variant | Correct | Out of turns | Turns | Sent | Recomputed | Time |
|---|---|---|---|---|---|---|
| `before`: 1,500 start+end cut, stub after 2 | 11/18 | 7 | 12.3 | 42k | 29k | 75 s |
| `paged`: 4,000-char pages with the next offset | 13/18 | 4 | 10.2 | 36k | 23k | 54 s |
| `paged_keep`: as `paged`, pages never stubbed | **18/18** | 0 | 5.7 | 17k | **4.2k** | 30 s |
| `paged_all`: as `paged_keep`, plus outline and final answer | 18/18 | 0 | 5.7 | 18k | 4.6k | 26 s |
| `paged8k_all`: as `paged_all`, 8,000-char pages | 18/18 | 0 | **4.0** | **11k** | 5.1k | **23 s** |

- **Stubbing is what breaks document reading.** Clean pages alone barely helped; keeping them made
  every answer correct and cut recomputation by 85%, because the model stopped re-reading.
- **8k pages** saved 1.7 turns and a third of the tokens sent over 4k pages. Peak context stayed at
  5–6k tokens for every variant: these files fit easily.
- **An outline of headings or functions with offsets** at the top of the first page changed nothing.
- **The final no-tools answer** never fired: with pages kept, no run ran out of turns.
- The single lookup (`adr3_needle`) was correct in every variant.

### 3.8 The change, ported and checked on both benchmarks

Ported to `harness.py` and `tools.py`: `read_file` returns 8,000-char pages marked with the range
and the next offset; the harness does not cut them (`Tool.paged`) and does not stub them early; when
turns run out the agent makes one call without tools for a best-effort answer.

| | Before | After |
|---|---|---|
| Documents (3.7 tasks, 6 × 3): correct | 11/18 | **18/18** |
| Documents: sent / recomputed / time | 42k / 29k / 75 s | **10.9k / 4.0k / 22 s** |
| Single facts (3.4 tasks, 6 × 4): correct | 24/24 | 24/24 |
| Single facts: sent / recomputed / time | 4.2k / 1.8k / 8.0 s | 7.3k / 3.7k / 10.0 s |

The "before" single-fact run was repeated fresh for this comparison; it matches 3.4 (4.2k sent,
1.8k recomputed). Lookups got dearer because the model opens each file with `read_file` before it
greps, and now sees 8k of it instead of 1,500 chars. Most of it is the `incident` task: four files
read in one turn, so four pages in every later prompt (9.3k → 27k sent). One document question now
saves about 31k sent and 25k recomputed; one lookup costs about 3k and 1.9k more.

### 3.9 Keeping pages only while the model pages

Keeping every page means a page opened once for a lookup stays until a trim. The rule tried here:
keep a file's pages only once the model has asked for a later page of it (an `offset` above 0);
otherwise stub it like any result.

| | Keep every page | Keep while paging |
|---|---|---|
| Single facts: sent / recomputed / time | 7.3k / 3.7k / 10.0 s | 7.4k / 3.7k / 11.2 s |
| Documents: correct, sent / recomputed | 18/18, 10.9k / 4.0k | 18/18, 11.4k / 4.1k |
| Long sessions (4 × 12 questions): correct | 48/48 | 48/48 |
| Long sessions: sent / recomputed per session | 80k / 5.1k | **51k** / 5.3k |
| Long sessions: cache hit rate / peak context | 94% / 6.6k | 90% / **4.3k** |

The short benchmarks finish in about three turns, before any page is old enough to stub, so they
cannot tell the two apart. In long sessions the rule sends about 35% less, at the same recomputation:
stubbing an old page invalidates a little of the cache, about what sending less saves. Long sessions
are back to their cost before 3.7 (54k sent, 5.3k recomputed in 3.5). The rule was kept.

The long sessions ran at 16k and 8k budgets, 2 sessions each; no trim fired at either, so the four
sessions per version are pooled. They vary a lot: two sessions of the same version sent 107k and 53k.

### 3.10 Retrieving the relevant part of a file (no harness change)

Could `read_file(path, goal)` return only the chunks of a long file that matter to the goal?
`experiments/retrieval.py` splits six files (this thesis and the three Icarus ADRs from 3.7,
`harness.py`, and the 58 KB log) into chunks of about 800 chars, and ranks them against 29 goals: 19 phrased in
other words than the file uses, 9 using the file's own terms, 1 whole-document question. It reports
where the chunk holding the answer's exact text ranks.

| Method | Top 1 | Top 3 | Top 5 | MRR | Worst |
|---|---|---|---|---|---|
| Keyword (BM25) | 9 | 18 | 21 | 0.50 | 25 |
| Vector (Qwen3-Embedding-0.6B) | **12** | 20 | 25 | **0.60** | 11 |
| Hybrid: reciprocal rank fusion, k=10 | 10 | **21** | **26** | 0.57 | **7** |

- **Vector search wins on paraphrase** (17 of 19 in the top 5), e.g. "which worker crashed" when the
  log says FATAL: keyword search ranked it 25th of 75.
- **Keyword search wins on exact terms** (9 of 9 in the top 3; vector 6), such as
  `handoff/<feature>/` or "Deferred".
- **The hybrid is never the best at either but avoids both failures**: worst rank 7, and the most
  goals in the top 5. Use it when returning several chunks; vector alone when returning one.
- **No method finds "the argument" of a document** (ranks 3–11): whole-document questions still need
  the whole document (3.7).
- **Embedding is slow on this setup**: about 1,000 chars/s on CPU (112 s for the six files), about
  4× slower than letting the main model prefill the file. Retrieval only pays with an index built in
  the background and kept by file hash. A query takes 30–80 ms; keyword scoring is negligible.

Retrieval was deferred until the agent has persistent memory, which needs the same index and storage.

### 3.11 Memory that outlives the window (16 December)

The window cannot hold a long conversation, and 3.5 left two gaps: a trim deep enough to drop
earlier answers loses what they found, and nothing survives a new session. The change: a
conversation store (`memory_store.py`, SQLite) behind the window. Every turn is logged to it by
the harness, not by the model (which rarely calls `save_note`, section 6). Before each question
the most relevant earlier turns are recalled into the prompt (FTS5 BM25, plus vectors when the
embedding server answers, RRF k=10 as in 3.10), and a `recall` tool searches the rest. At a trim,
the dropped turns are summarised into one block at the start of the window with the notes, where
the trim has already changed the prompt.

`experiments/memory_bench.py`: phase 1 asks the 12 long-session questions at a budget small
enough that trims drop earlier answers; phase 2 asks six questions about what phase 1 found,
**with no file tools**, so only memory can answer. With the store, phase 2 runs in a *new
session* of the conversation (an empty window); without it, in the same window, as a restarted
worker does today. "Of found" counts phase 2 answers whose facts phase 1 actually found.

**Qwen4-35B-A3B, 4k budget, 2 sessions each:**

| | Phase 1 | Phase 2 (of found) | Sent | Recomputed | Trims | Time per session |
|---|---|---|---|---|---|---|
| window (before) | 23/24 | 9/12 | 90k | 20k | 4.0 | 148 s |
| store, model summary | 24/24 | 12/12 | 84k | 22k | 3.0 | 130 s |
| store, extractive | 24/24 | 12/12 | 66k | 17k | 1.5 | 78 s |
| store, extractive, recall floor | 24/24 | 12/12 | 60k | 20k | 1.0 | 74 s |
| as above, with vectors | 24/24 | 12/12 | 66k | 23k | 1.5 | 91 s |

- **Without the store, trimmed answers are gone**: "I can't give you a number I can't see".
- **A summary written by the model gives nothing over an extractive one** (the dropped questions
  and the start of their answers) and costs about 11 s a time, mostly reasoning. Its request
  does reuse the cached prompt, so the cost is generation, not prefill. Extractive is the default.
- The first store runs recalled less than they could on small budgets: 5% of a 4k budget (about
  800 chars) holds no whole earlier exchange, and the recall stopped at the first hit that did not
  fit. It now has a 1,200-char floor and shortens the best hit instead (the "recall floor" row).
- This benchmark cannot show what vectors add: its questions use the words of the answers. 3.10
  is the evidence for them (paraphrase). Embedding on the CPU added time per session.

**LFM2.5-8B-A1B on the CPU (16k context), same benchmark, 2 sessions each:**

| | Budget | Phase 1 | Phase 2 (of found) | Recomputed | Time per session |
|---|---|---|---|---|---|
| window | 4k | 13/24 | 5/9 | 38k | 372 s |
| store, extractive | 4k | 10/24 | 5/5 | 81k | 396 s |
| store, model summary | 4k | 17/24 | 8/9 | 99k | 593 s |
| window | 12k | 12/24 | 5/7 | 57k | 368 s |
| store, extractive | 12k | 14/24 | 5/8 | 146k | 422 s |

- **The small model is the limit, not memory**: it gets about half of phase 1 wrong at either
  budget (wrong file, a guessed number, or tool calls written as JSON text instead of made, which
  happened with and without the store).
- At 4k the store recalled what the model had found (5/5 and 8/9, against 5/9 without it); at
  12k, where the window rarely trims, it made no difference (5/8 against 5/7) and cost 2.5× the
  recomputation: recalled text and its stubbing, a bigger block, and more tool calls. Two
  sessions are too few to say more.
- **Model summaries are too slow on a CPU model**: about 27 s each, 10 per session, for 593 s a
  session. Its phase 1 was the best of the four 4k runs (17/24), which may be chance at this
  sample size; it is not worth that time on this hardware.
- Answers are normalised before grading (the model writes "Worker‑5" with a non-breaking hyphen);
  the saved results were re-graded, which changed one answer.
- 12k is what `size_budget` gives this model: it prefills about 1,600 tok/s on the CPU (1B active
  parameters), so the stall cap (40k) is not the limit; its 16k context less the reply reserve is.

**Budget from the model** (`harness.size_budget`): the per-slot context from llama.cpp's
`/props`, less a reply reserve (4,096 tokens or a quarter of the context), capped so that a trim,
which recomputes about `low` of the budget, takes at most 20 s at the measured prefill speed (the
fastest sample, since fixed per-request costs only make one look slower). Qwen4 on this machine:
about 32-40k; LFM2.5 at 16k context: 12k. Below 16k the tool output cap and page size scale down
to 1,000 and 4,000 chars, values measured to work in 3.1-3.7.

## 4. What changed in `harness.py`

| Change | Where |
|---|---|
| Tool output cut to 1,500 characters, start (2/3) and end (1/3) kept (except `read_file`, below) | `MAX_TOOL_OUTPUT_CHARS`, `HEAD_SHARE`, `truncate()` |
| The notice gives the exact offset to read next for tools with an `offset` argument, and says to narrow the command (`grep`, `head`, `tail`, `sed`) for others | `truncate()` |
| A tool result is stubbed once 2 assistant turns have followed it | `STUB_AFTER_TURNS`, `Memory._stub_used()` |
| The history trim deletes tool work before earlier questions and answers | `Memory.fit()`, `_is_tool_work()` |
| The system prompt counts the model's own earlier answers as reliable | `SYSTEM_PROMPT` |
| The hint on cut unread results no longer gives a wrong offset | `Memory._cut_unread()` |
| `read_file` returns 8,000-char pages with the next offset, and is not cut | `tools.READ_PAGE_CHARS`, `Tool.paged`, `PAGE_MARK` |
| Pages of a file the model reads page by page are not stubbed early | `Memory._stub_used()`, `Memory._files_being_read()` |
| Out of turns, one more call without tools gives a best-effort answer | `FINAL_ANSWER`, `Agent._final_answer()` |

## 5. Rejected ideas

| Idea | Why |
|---|---|
| Not sending earlier reasoning back | no savings; reasoning was not the bloat |
| Caps of 3,000 or 6,000 characters | more tokens than 1,500, no accuracy gain |
| Spilling cut command output to a file | the model almost never read it |
| A start-only cut of any size | it hides end-of-output errors and causes re-runs |
| Cutting and stubbing `read_file` like other tools | whole-document questions fail (3.7) |
| An outline at the top of a file's first page | no change in turns or answers (3.7) |
| Keeping every page until a trim | 35% more context in long sessions than keeping them only while paging (3.9) |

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
- **Document answers are graded by keywords**, which shows that facts are present, not that the
  summary is sound. The documents are 11–20k chars; much longer ones would need trims.
- **Retrieval ranks** (3.10) use goals written after reading the files, and say whether the answer's
  text is in a chunk, not whether the model then answers correctly.

## 7. Next steps

1. ~~Make recall survive deep trims.~~ Done (3.11): the conversation store, recall before each
   question, an extractive summary at each trim.
2. ~~Wire the harness up.~~ Done: `daex.py` runs the agent on the local model with read-only
   tools (`list_dir`, `find_files`, `search`, `read_file`).
3. Re-run the benchmark on real tasks from this project, and on a second model.
4. Win back the cost of single-fact lookups (3.8): for example a smaller first page (4k at offset 0,
   8k after it), checked on both benchmarks.
5. With persistent memory: index files in the background by content hash, and let `read_file`
   take a goal and return hybrid-ranked chunks (3.10) for long files and specific goals; keep
   whole-file reading for small files and whole-document questions. At a trim, replace a file's
   pages with its path, hash and the chunks relevant to the task, rather than a summary of it.

## Appendix: reproducing

```sh
cd experiments
python bench.py run --strategies baseline,harness --repeats 4 --out results/x.jsonl
python bench.py summary results/x.jsonl
python long_session.py --strategies baseline,harness --repeats 3 --out results/long_x.jsonl
python long_session.py --summary --out results/long_x.jsonl
python kv_depth.py --out results/kv_x.jsonl
python doc_read.py run --variants before,paged8k_all,harness --repeats 3 --out results/doc_x.jsonl
python doc_read.py summary results/doc_x.jsonl
python retrieval.py      # needs the embedding server on :8090 for queries
python memory_bench.py run --strategies window,store_extractive --budget 4000 --repeats 2 \
    --out results/memory_x.jsonl          # --endpoint for another model; *_vec needs :8090
python memory_bench.py summary results/memory_x.jsonl
```

`bench.py run` regenerates `experiments/fixture/` each time. The `harness` strategy (and variant, in
`doc_read.py`) runs the current `harness.Agent` unmodified; the others are subclasses. Earlier
versions of the harness are in `.backup/`: `harness.v4.py` before 3.8, `harness.v5.py` keeping every
page (3.8), `harness.v6.py` keeping pages while paging (3.9, the current one).

| Results file | Section |
|---|---|
| `results/round1.jsonl` | 3.1 |
| `results/round2.jsonl` | 3.2 |
| `results/round3.jsonl` | 3.3 |
| `results/validate.jsonl`, `results/validate2.jsonl` | 3.4, 3.5 |
| `results/long.jsonl`, `long_m5.jsonl`, `long_m5_fix.jsonl`, `long_m4.jsonl` | 3.5 |
| `results/kv_depth.jsonl` | 3.6 |
| `results/doc_read.jsonl` (its `current` variant is `before`) | 3.7 |
| `results/port_before.jsonl`, `port_after.jsonl`, `doc_read_port.jsonl` | 3.8 |
| `results/port_paging.jsonl`, `doc_read_paging.jsonl`, `long_paging.jsonl`, `long_keepall.jsonl` | 3.9 |
| `results/retrieval.jsonl` | 3.10 |
| `results/memory_qwen4_4k.jsonl`, `memory_qwen4_4k_fix.jsonl`, `memory_lfm25_4k.jsonl`, `memory_lfm25_12k.jsonl` | 3.11 |
| `results/*.transcripts.jsonl` | every message of each run, for rounds 2–3 and the checks |
