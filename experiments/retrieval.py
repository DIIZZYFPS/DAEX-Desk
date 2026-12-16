"""Find the part of a file that matches a goal: keyword (BM25), vector, or both (RRF).

Asks whether read_file(path, goal) could return only the relevant chunks of a long file.
Chunks of about 800 chars; for each goal, the rank of the chunk holding the answer's
exact text. Embeddings come from the local embedding server (Qwen3-Embedding-0.6B on
:8090, CPU-only) and are cached by file hash in results/retrieval_embeddings.json.

    python retrieval.py            # prints the table and writes results/retrieval.jsonl
"""

import hashlib
import json
import math
import re
import time
import urllib.request
from pathlib import Path

import fixture_gen

HERE = Path(__file__).resolve().parent
CORPUS = HERE / "doc_corpus"
LOG = str(fixture_gen.ROOT / "logs/server.log")
CACHE = HERE / "results/retrieval_embeddings.json"
OUT = HERE / "results/retrieval.jsonl"

E = "http://127.0.0.1:8090/v1/embeddings"
def embed(texts):
    out = []
    for i in range(0, len(texts), 32):
        req = urllib.request.Request(E, json.dumps({"input": texts[i:i+32], "model": "x"}).encode(), {"Content-Type": "application/json"})
        d = json.load(urllib.request.urlopen(req, timeout=120))
        out += [x["embedding"] for x in sorted(d["data"], key=lambda x: x["index"])]
    return out
def norm(v): n = math.sqrt(sum(x*x for x in v)); return [x/n for x in v]
def chunks(text, size=800):
    # paragraph-aware chunks with char offsets
    res, start, cur = [], 0, ""
    pos = 0
    for para in re.split(r"(\n\s*\n)", text):
        if len(cur) + len(para) > size and cur:
            res.append((start, cur)); start, cur = pos, ""
        cur += para; pos += len(para)
    if cur: res.append((start, cur))
    # split overlong chunks (log lines w/o blank lines)
    out = []
    for s, c in res:
        while len(c) > size * 1.5:
            cut = c.rfind("\n", 0, size) or size
            out.append((s, c[:cut])); s += cut; c = c[cut:]
        out.append((s, c))
    return out
def q(goal): return f"Instruct: Given a goal, retrieve the file passages that help achieve it\nQuery: {goal}"


if not Path(LOG).exists():
    fixture_gen.build()
cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
D = I = f"{CORPUS}/"  # D: DAEX-Desk files, I: Icarus ADRs
G = [
 (D+"THESIS.md","what is the main argument of the document","Most of the context","whole"),
 (D+"THESIS.md","how did the cache hit rate change after porting the new trimming into the harness","54%","para"),
 (D+"THESIS.md","does the KV cache get slower as it fills up","635 MiB","para"),
 (D+"THESIS.md","why was spilling tool output to a file rejected","spill","exact"),
 (D+"THESIS.md","what was eager stubbing and was it kept","STUB_AFTER","exact"),
 (D+"THESIS.md","how do I reproduce the long session runs","long_session.py","para"),
 (LOG,"find the fatal error that crashed the server","E4127","para"),
 (LOG,"which worker crashed and when","FATAL","para"),
 (LOG,"are there upstream timeouts","E1002","exact"),
 (I+"0002-project-teams-channel-and-budgets.md","what are the default limits on how many messages agents can send","20 messages per 10 minutes","para"),
 (I+"0002-project-teams-channel-and-budgets.md","how does the system stop two agents from looping messages back and forth forever","counted across both channel kinds","para"),
 (I+"0002-project-teams-channel-and-budgets.md","where do project artifacts and handoff files live","handoff/<feature>/","exact"),
 (I+"0002-project-teams-channel-and-budgets.md","how does a lead know a cached answer is out of date","Freshness without a model","para"),
 (I+"0002-project-teams-channel-and-budgets.md","why not let all agents talk in one shared chat","square of team size","para"),
 (I+"0002-project-teams-channel-and-budgets.md","what happens to worktrees when a feature finishes","removes worktrees after landing","exact"),
 (I+"0003-portal-stream-api-and-surfaces.md","can a client catch up on events it missed while disconnected","since=<id>","para"),
 (I+"0003-portal-stream-api-and-surfaces.md","how does stopping a turn work while the agent is busy","handled the moment they arrive","para"),
 (I+"0003-portal-stream-api-and-surfaces.md","how is the phone app authenticated","who owns the connecting","para"),
 (I+"0003-portal-stream-api-and-surfaces.md","what features are postponed to later phases","Deferred to later phases","exact"),
 (I+"0004-profiles-secrets-setup-and-extensions.md","what happens if the service starts before secrets are available","waiting for secrets","para"),
 (I+"0004-profiles-secrets-setup-and-extensions.md","how do I move my .env file into the secret store","import-env <file>","exact"),
 (I+"0004-profiles-secrets-setup-and-extensions.md","where are secrets stored on a server with no desktop","Encrypted file","para"),
 (I+"0004-profiles-secrets-setup-and-extensions.md","what does the doctor command check","config, secrets, endpoints, units","exact"),
 (I+"0004-profiles-secrets-setup-and-extensions.md","why not use only the OS keyring","fails on headless machines","exact"),
 (D+"harness.py","how are tool results shortened after the model has used them","def _stub_used","para"),
 (D+"harness.py","what happens when the model's reply is cut off at the token limit","half-written tool call","para"),
 (D+"harness.py","how does the token estimate get corrected with real usage","def calibrate","para"),
 (D+"harness.py","where are notes kept so trimming can't remove them","def _pin_notes","para"),
 (D+"harness.py","what is the default size limit for tool output","MAX_TOOL_OUTPUT_CHARS = 1_500","para"),
]
STOP = set("a an the of to in on for and or is are was were be do does did how what which why where when who can i my it its this that with from by not only all one".split())
toks = lambda s, stop: [t for t in re.findall(r"\w+", s.lower()) if not (stop and t in STOP)]
def bm25(cs, goal, stop):
    docs = [toks(c, stop) for _, c in cs]; N = len(docs); avg = sum(map(len, docs))/N or 1
    qt = set(toks(goal, stop)); df = {t: sum(t in d for d in docs) for t in qt}; out = []
    for d in docs:
        s = 0
        for t in qt:
            tf = d.count(t)
            if tf: s += math.log(1+(N-df[t]+.5)/(df[t]+.5)) * tf*2.2/(tf+1.2*(.25+.75*len(d)/avg))
        out.append(s)
    return out
def ranks(scores): return sorted(range(len(scores)), key=lambda i: -scores[i])
def rrf(*rankings, k=60, w=None):
    w = w or [1]*len(rankings); s = {}
    for r, wt in zip(rankings, w):
        for pos, i in enumerate(r): s[i] = s.get(i, 0) + wt/(k+pos+1)
    return sorted(s, key=lambda i: -s[i])
files, t_embed = {}, 0
for path in sorted({g[0] for g in G}):
    text = Path(path).read_text(); cs = chunks(text)
    key = hashlib.sha256(text.encode()).hexdigest()
    if key not in cache:
        t0 = time.time(); cache[key] = [norm(v) for v in embed([c for _, c in cs])]; t_embed += time.time()-t0
        CACHE.write_text(json.dumps(cache))
    files[path] = (cs, cache[key])
OUT.unlink(missing_ok=True)
print(f"new embedding time {t_embed:.0f}s; chunks:", {Path(p).name: len(v[0]) for p, v in files.items()})
rows = []
for path, goal, needle, kind in G:
    cs, vecs = files[path]
    qv = norm(embed([q(goal)])[0])
    vr = ranks([sum(a*b for a, b in zip(qv, v)) for v in vecs])
    br = ranks(bm25(cs, goal, False)); bs = ranks(bm25(cs, goal, True))
    R = {"bm25": br, "bm25+stop": bs, "vector": vr, "rrf60": rrf(vr, bs), "rrf10": rrf(vr, bs, k=10),
         "rrf60 v2:1": rrf(vr, bs, w=[2, 1])}
    rel = {i for i, (_, c) in enumerate(cs) if needle in c}
    assert rel, (goal, needle)
    row = {m: min(r.index(i) for i in rel)+1 for m, r in R.items()}
    rows.append((Path(path).name, goal, kind, len(cs), row))
    with OUT.open("a") as out:
        out.write(json.dumps({"file": Path(path).name, "goal": goal, "kind": kind, "chunks": len(cs), "ranks": row}) + "\n")
names = list(rows[0][4])
def stats(sub):
    out = {}
    for m in names:
        rk = [r[4][m] for r in sub]
        out[m] = (sum(x == 1 for x in rk), sum(x <= 3 for x in rk), sum(x <= 5 for x in rk), sum(1/x for x in rk)/len(rk), max(rk))
    return out
print(f"\n{'goal':62} {'file':14} n  " + " ".join(f"{m:>10}" for m in names))
for f, g, k, n, row in rows:
    print(f"{g[:62]:62} {f[:14]:14} {n:2} " + " ".join(f"{row[m]:>10}" for m in names))
for label, sub in [("ALL", rows), ("paraphrase", [r for r in rows if r[2]=="para"]), ("exact-term", [r for r in rows if r[2]=="exact"])]:
    print(f"\n{label} ({len(sub)} goals): top1 / top3 / top5 / MRR / worst")
    for m, (a, b, c, mrr, worst) in stats(sub).items():
        print(f"  {m:11} {a:2} / {b:2} / {c:2} / {mrr:.2f} / {worst}")
