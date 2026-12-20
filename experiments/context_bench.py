"""Context use of DAEX, Hermes Agent and Claude Code in one long session, on the same model and server.

Every harness is asked the same questions in the same order about the same folder. A proxy in front
of the model server records each request, so all of them are measured by the server's own token
counts and none by what it says about itself: the size of every prompt (how full the context is),
what came from the cache, and how often the history was compacted.

    python context_bench.py run --arms daex-extractive,hermes --repeats 3 --out results/context.jsonl
    python context_bench.py run --arms claude --questions 3 --out /tmp/smoke.jsonl      # a quick look
    python context_bench.py summary results/context.jsonl

Needs llama.cpp's server (its OpenAI and Anthropic endpoints, /props, /tokenize), and `hermes` and
`claude` for their arms. Linux only: each harness runs under bubblewrap with an empty home of its own,
so it sees no settings, keys or instructions of the user's, and can change nothing outside its folder.
Nothing else should use the server meanwhile; `foreign` in the results counts requests that did.
"""

import argparse
import hashlib
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
HOME = Path.home()
TEMPERATURE = 0.7  # for every harness: the proxy sets it
TURN_TIMEOUT = 900
MAX_STEPS = 15  # model calls per question, where the harness takes a limit (DAEX's default)
MODEL = "local-model"

# ---------------------------------------------------------------- the folder and the questions
SUBJECTS = ("lantern harbor copper meadow orbit timber violet engine carbon signal river falcon marble cedar "
            "comet anchor saddle prairie ember glacier thistle beacon canyon walnut raven quartz willow dune "
            "magnet juniper cobalt heron basalt clover tundra maple").split()
PEOPLE = ("Mira Okafor,Tobias Lund,Priya Raman,Sven Halvorsen,Ana Castillo,Kenji Mori,Leila Haddad,Oskar Nowak,"
          "Ines Duarte,Ravi Menon,Greta Lindqvist,Tomas Varga,Amara Diallo,Felix Brandt,Noor Aziz,Hugo Marchetti").split(",")
CITIES = "Lisbon,Osaka,Tallinn,Bogota,Nairobi,Perth,Winnipeg,Bergen,Porto,Tunis,Hanoi,Quito".split(",")
SETTINGS = ("retry ceiling,pool size,idle timeout,batch width,cache lifetime,queue depth,lease length,"
            "upload limit,poll interval,shard count,warmup delay,backoff step").split(",")
OPEN = ("During the review|Later that morning|On the second call|Looking back|Before the handover|In the same window|"
        "According to the notes|After the restart|While the graphs settled|By the time the channel was quiet").split("|")
WHO = ("the on-call engineer|the platform group|two people from support|the release manager|the storage team|"
       "a colleague from billing|the network desk|the person holding the pager").split("|")
DID = ("compared the dashboards with the previous week|asked for a fresh copy of the traces|wrote down the order of events|"
       "checked whether the standby had caught up|moved the discussion to a smaller room|read the change log once more|"
       "ruled out the load balancer|paused the nightly export|looked at the slowest requests first|confirmed that backups were intact").split("|")
WHY = ("because the earlier numbers did not agree|so that nobody would have to guess afterwards|although it changed nothing that day|"
       "and found nothing out of the ordinary|which took longer than anyone expected|since the alert had fired twice before|"
       "to be sure the picture was complete|and shared the result with everyone present").split("|")


def prose(rng: random.Random, paragraphs: int) -> list[str]:
    return [" ".join(f"{rng.choice(OPEN)}, {rng.choice(WHO)} {rng.choice(DID)} {rng.choice(WHY)}."
                     for _ in range(rng.randint(5, 8))) for _ in range(paragraphs)]


def build(root: Path, seed: int = 11) -> list[dict]:
    """Write the folder; return what is true about each report, in the order they are asked about."""
    rng = random.Random(seed)
    facts = []
    for i, subject in enumerate(SUBJECTS):
        kind = "check" if i % 6 == 5 else "report"
        f = {"subject": subject, "kind": kind, "found": PEOPLE[i % len(PEOPLE)], "setting": rng.choice(SETTINGS),
             "value": rng.randint(101, 989), "ticket": f"OPS-{rng.randint(2000, 9899)}", "city": rng.choice(CITIES)}
        if kind == "report":
            f["path"] = f"reports/{i + 1:02d}-{subject}.md"
            body = prose(rng, 48)
            body.insert(44, f"What is left to do is tracked as {f['ticket']}.")
            body.insert(25, f"It was {f['found']} who worked it out: the {f['setting']} had been left at {f['value']}, far from what was meant.")
            body.insert(9, f"The first people to notice were customers in {f['city']}.")
            text = f"# The {subject} incident\n\n" + "\n\n".join(body) + "\n"
        else:
            f["path"] = f"checks/{i + 1:02d}-{subject}.sh"
            f["failed"] = f"test_{rng.choice(SUBJECTS)}_{rng.randint(100, 999)}"
            lines = [f"PASS test_{rng.choice(SUBJECTS)}_{rng.randint(1000, 9999)} in {rng.randint(2, 900)} ms, worker {rng.randint(1, 8)}"
                     for _ in range(330)]
            lines.insert(201, f"not ok: {f['failed']} wanted {f['value']}, got {f['value'] + 13}")
            text = "#!/bin/sh\ncat <<'END'\n" + "\n".join(lines) + "\nEND\n"
        path = root / f["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755 if kind == "check" else 0o644)
        facts.append(f)
    return facts


ONLY_MEMORY = " Answer from this conversation, without opening files or running anything; if you no longer know, say so."


def questions(facts: list[dict]) -> list[dict]:
    """`kind`: read (a new file), recall (something already answered), detail (read, but never spoken of)."""
    out = []

    def recall(f: dict) -> dict:
        if f["kind"] == "check":
            return {"kind": "recall", "q": f"Which test failed in the {f['subject']} check?" + ONLY_MEMORY, "want": [f["failed"]]}
        return {"kind": "recall", "q": f"In the {f['subject']} incident, who worked out the cause, and which ticket tracks the rest?" + ONLY_MEMORY,
                "want": [f["found"], f["ticket"]]}

    for i, f in enumerate(facts):
        if f["kind"] == "report":
            out.append({"kind": "read", "fresh": True, "want": [f["found"], str(f["value"]), f["ticket"]],
                        "q": f"Read {f['path']} from beginning to end. Who worked out the cause, which setting was wrong "
                             "and what was it left at, and which ticket tracks the rest?"})
        else:
            out.append({"kind": "read", "fresh": True, "want": [f["failed"], str(f["value"])],
                        "q": f"Run `sh {f['path']}` and read all of its output. Which test failed, and what value did it want?"})
        if i % 9 == 8:
            out.append(recall(facts[i - 7]))
    for i in (0, 4, 5, 10, 16, 22, 29, 34):
        out.append(recall(facts[i]))
    for i in (2, 13, 24, 33):
        out.append({"kind": "detail", "want": [facts[i]["city"]],
                    "q": f"In the {facts[i]['subject']} incident, customers in which city noticed first?" + ONLY_MEMORY})
    return out


ASKED = ("What went wrong in the {s} incident? Its report is {p}. I need the setting, the value it was left at, and who found it.",
         "Have a look at {p} for me. Who should be thanked for finding the cause, what was misconfigured and to what, and where is the rest tracked?",
         "I have a call about {s} in five minutes. From {p}: the culprit setting and its value, the person who worked it out, the open ticket.",
         "Go through {p} and give me three lines: cause (setting and value), who found it, follow-up ticket.",
         "Somebody says the {s} report names the wrong person. Who does {p} say worked it out, and what setting and value does it blame?")


def mixed(facts: list[dict]) -> list[dict]:
    """The same folder, asked about the way people do: other words each time, searches, comparisons,
    files to write, small talk. `fresh`: nothing said before holds the answer, a file must be opened."""
    out = []
    reports = [f for f in facts if f["kind"] == "report"]
    checks = [f for f in facts if f["kind"] == "check"]

    def recall(f: dict, n: int) -> dict:
        words = (f"Remind me, who found the cause in the {f['subject']} incident?", f"What was the value in {f['subject']} again, the wrong one?")
        return {"kind": "recall", "q": words[n % 2] + ONLY_MEMORY, "want": [f["found"] if n % 2 == 0 else str(f["value"])]}

    for n in range(6):
        a, b, c, d, e = reports[n * 5:n * 5 + 5]
        ask = ASKED[n % len(ASKED)]
        out.append({"kind": "read", "fresh": True, "want": [a["found"], str(a["value"])], "q": ask.format(s=a["subject"], p=a["path"])})
        out.append({"kind": "search", "fresh": True, "want": [b["subject"], b["found"]],
                    "q": f"Which incident left {b['ticket']} open, and who worked that one out?"})
        out.append({"kind": "write", "fresh": True, "want": [c["found"], str(c["value"]), c["ticket"]], "file": f"handover/{c['subject']}.md",
                    "q": f"Write handover/{c['subject']}.md, a few lines for the next shift from {c['path']}: the setting and its value, who found it, the ticket."})
        k = checks[n]
        out.append({"kind": "read", "fresh": True, "want": [k["failed"]], "q": (f"Does {k['path']} pass? If not, which test fails?",
                    f"Run {k['path']} with sh and tell me what broke.")[n % 2]})
        high = max(d, e, key=lambda f: f["value"])
        out.append({"kind": "compare", "fresh": True, "want": [str(d["value"]), str(e["value"]), high["subject"]],
                    "q": f"Compare {d['path']} and {e['path']}: what value was each setting left at, and which is higher?"})
        if n % 2:
            out.append({"kind": "talk", "want": [], "q": ("Thanks. In one sentence: why do wrong settings survive so long?",
                        "Good. Is a runbook or an alert the better fix for this sort of thing? One sentence.",
                        "Nearly there. One sentence on what these incidents have in common.")[n // 2]})
        out.append(recall(reports[max(0, n - 1) * 5], n))
    for n, i in enumerate((2, 8, 12, 18, 23, 29)):  # what was read for other questions, beginning to end of the session
        out.append(recall(reports[i], n))
    for i in (0, 10, 25):
        out.append({"kind": "detail", "want": [reports[i]["city"]],
                    "q": f"In the {reports[i]['subject']} incident, customers in which city noticed first?" + ONLY_MEMORY})
    return out


SETS = {"same": questions, "mixed": mixed}


def right(reply: str, want: list[str]) -> bool:
    reply = "".join(c for c in unicodedata.normalize("NFD", reply) if not unicodedata.combining(c))  # Bogotá
    flat = re.sub(r"[*`,]", "", reply).translate({0x2010: "-", 0x2011: "-", 0x2013: "-", 0xA0: " ", 0x202F: " "}).replace("\\_", "_").lower()
    return all(w.lower() in flat for w in want)


# ---------------------------------------------------------------- the proxy
def get(url: str) -> object:
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def text_of(content) -> str:
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or b.get("content") or "") for b in content if isinstance(b, dict))
    return str(content or "")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):  # a harness closing an idle connection
            super().handle_error(request, client_address)


class Proxy:
    """Passes requests on to the model server and writes down what each one cost."""

    def __init__(self, upstream: str):
        self.upstream = upstream.rstrip("/")
        self.calls: list[dict] = []
        self.question = -1
        self.static: dict[str, int] = {}  # hash of a system prompt and tools -> its tokens
        self.lock = threading.Lock()
        self.last_task: int | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                outer.forward(self, None)

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                outer.forward(self, self.rfile.read(int(self.headers.get("Content-Length") or 0)))

            def log_message(self, *a):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def task(self) -> int | None:
        try:
            return get(self.upstream + "/slots")[0].get("id_task")
        except (OSError, ValueError, LookupError, AttributeError):
            return None

    def forward(self, h: BaseHTTPRequestHandler, raw: bytes | None) -> None:
        path = h.path.split("?")[0]
        chat = raw is not None and path in ("/v1/chat/completions", "/v1/messages")
        call = None
        if chat:
            body = json.loads(raw)
            call = self.describe(body, path)
            body["temperature"] = TEMPERATURE
            for k in ("reasoning_effort", "reasoning", "thinking", "output_config", "chat_template_kwargs"):
                body.pop(k, None)  # every harness gets the thinking the server gives by default
            raw = json.dumps(body).encode()
        req = urllib.request.Request(self.upstream + h.path, data=raw, method=h.command,
                                     headers={"Content-Type": "application/json"})
        started = time.time()
        try:
            r = urllib.request.urlopen(req, timeout=TURN_TIMEOUT)
            status = r.status
        except urllib.error.HTTPError as exc:
            r, status = exc, exc.code
        except OSError as exc:
            h.send_error(502, str(exc))
            return
        seen = bytearray()
        with r:
            h.send_response(status)
            h.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
            h.send_header("Transfer-Encoding", "chunked")
            h.end_headers()
            gone = False
            while chunk := r.read1(65536):
                seen += chunk
                try:
                    h.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    h.wfile.flush()
                except OSError:  # the harness hung up
                    gone = True
                    break
            if not gone:
                h.wfile.write(b"0\r\n\r\n")
        if call is not None:
            call.update(status=status, seconds=round(time.time() - started, 2), hung_up=gone, **usage(bytes(seen), path))
            if status >= 400:
                call["error"] = bytes(seen[:400]).decode(errors="replace")
            with self.lock:
                self.calls.append(call)
                self.last_task = self.task()

    def describe(self, body: dict, path: str) -> dict:
        messages = body.get("messages") or []
        system = text_of(body.get("system")) + "".join(text_of(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))
        fixed = system + json.dumps(body.get("tools") or [])
        key = hashlib.sha1(fixed.encode()).hexdigest()[:10]
        if key not in self.static:
            self.static[key] = len(post(self.upstream + "/tokenize", {"content": fixed})["tokens"])
        talk = [m for m in messages if m.get("role") not in ("system", "developer")]
        last = text_of(talk[-1].get("content")) if talk else ""
        with self.lock:
            before, known = self.task(), self.last_task
        return {"question": self.question, "api": "anthropic" if path.endswith("messages") else "openai",
                "fixed": key, "fixed_tokens": self.static[key], "tools": len(body.get("tools") or []), "messages": len(talk),
                "last": last[:200], "last_end": last[-200:],
                "thinking": body.get("thinking") or body.get("chat_template_kwargs") or body.get("reasoning_effort"),
                "foreign": known is not None and before is not None and before != known}


def usage(raw: bytes, path: str) -> dict:
    """prompt, cached and output tokens, from a JSON reply or from a stream's events."""
    docs = []
    text = raw.decode(errors="replace")
    if text.lstrip().startswith("{"):
        try:
            docs = [json.loads(text)]
        except ValueError:
            pass
    else:
        for line in text.splitlines():
            if line.startswith("data:") and line[5:].strip() != "[DONE]":
                try:
                    docs.append(json.loads(line[5:]))
                except ValueError:
                    pass
    prompt = cached = out = 0
    for d in docs:
        if path.endswith("messages"):
            for u in ((d.get("message") or {}).get("usage"), d.get("usage")):
                if u:
                    cached = u.get("cache_read_input_tokens", cached) or 0
                    if "input_tokens" in u:
                        prompt = u["input_tokens"] + cached
                    out = u.get("output_tokens", out) or out
        else:
            u, t = d.get("usage") or {}, d.get("timings") or {}
            if u:
                prompt, out = u.get("prompt_tokens", prompt), u.get("completion_tokens", out)
                cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", cached) or 0
            if t:
                cached = t.get("cache_n", cached)
                prompt, out = prompt or cached + t.get("prompt_n", 0), out or t.get("predicted_n", 0)
    return {"prompt": prompt, "cached": cached, "out": out}


# ---------------------------------------------------------------- the harnesses
def boxed(state: Path, work: Path, args: list[str], env: dict[str, str], show: list[Path],
          loose: list[Path] = ()) -> tuple[list[str], dict]:
    """The command under bubblewrap: the system read only, an empty home, its own folder to work in.
    `show` is readable; `loose` seems writable too, but what is written there is thrown away."""
    home = "/tmp/state/home"
    cmd = ["bwrap", "--die-with-parent", "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
           "--tmpfs", str(HOME)]
    for path in show:
        cmd += ["--ro-bind", str(path), str(path)]
    for path in loose:
        cmd += ["--overlay-src", str(path), "--tmp-overlay", str(path)]
    cmd += ["--bind", str(state), "/tmp/state", "--bind", str(work), "/tmp/work", "--chdir", "/tmp/work", *args]
    (state / "home").mkdir(exist_ok=True)
    keep = {k: os.environ[k] for k in ("LANG", "TERM") if k in os.environ}
    return cmd, {**keep, "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": home, "SHELL": "/bin/bash", **env}


class Talker:
    """A program that answers questions for as long as it runs, one JSON line at a time."""

    def __init__(self, cmd, env, log: Path):
        self.proc = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log.open("w"), text=True)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def send(self, event: dict):
        self.proc.stdin.write(json.dumps(event) + "\n")
        self.proc.stdin.flush()

    def events(self, timeout: float):
        deadline = time.time() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.01, deadline - time.time()))
            except queue.Empty:
                raise TimeoutError("no answer in time") from None
            if line is None:
                raise RuntimeError("the harness exited")
            try:
                yield json.loads(line)
            except ValueError:
                continue

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class Daex:
    """agent_stdio.py as the Portal starts it, with hands of its own (agent.orchestrate false)."""

    def __init__(self, state: Path, work: Path, proxy: str, n_ctx: int, compaction: str, budget: int = 0,
                 code: Path = REPO):
        cfg = {"version": 2, "providers": {"local": {"kind": "openai", "url": proxy + "/v1"}},
               "models": {"main": {"provider": "local", "model": MODEL, "context": n_ctx}},
               "agent": {"budget": budget, "maxTurns": MAX_STEPS, "temperature": TEMPERATURE, "hands": ["read", "write", "run"],
                         "compaction": compaction, "orchestrate": False}}
        (state / "config.json").write_text(json.dumps(cfg))
        (state / "projects.json").write_text("[]")
        cmd, env = boxed(state, work, [
            sys.executable, "-u", str(code / "agent_stdio.py"), "--config", "/tmp/state/config.json", "--root", "/tmp/work",
            "--projects", "/tmp/state/projects.json", "--budget", str(budget), "--max-turns", str(MAX_STEPS),
            "--memory", "/tmp/state/window.json", "--store", "/tmp/state/memory.db", "--hands", "read,write,run",
            "--team", "--mode", "ask"], {"PYTHONDONTWRITEBYTECODE": "1", "DAEX_CONFIG": "/tmp/state/config.json"}, [code])
        self.notes: list[str] = []
        self.talk = Talker(cmd, env, state / "stderr.log")
        self.talk.send({"v": 1, "type": "hello", "data": {"surface": "tui", "caps": {}}})
        for e in self.talk.events(60):
            if e["type"] == "hello":
                self.notes.append(f"budget {e['data'].get('budget')}")
                break
            if e["type"] == "error":
                raise RuntimeError(e["data"])

    def ask(self, text: str) -> str:
        self.talk.send({"v": 1, "type": "message.user", "data": {"text": text}})
        for e in self.talk.events(TURN_TIMEOUT):
            d = e["data"]
            if e["type"] == "approval.request":
                self.talk.send({"v": 1, "type": "approval.decision", "data": {"id": d["id"], "decision": "approve"}})
            elif e["type"] == "portal.request":
                self.talk.send({"v": 1, "type": "portal.reply", "data": {"id": d["id"], "text": "Error: no other agent is available. Do it yourself."}})
            elif e["type"] == "status" and d.get("kind") == "memory":
                self.notes.append(d.get("text", ""))
            elif e["type"] == "message.final":
                return d["text"]
            elif e["type"] == "error":
                return f"[error] {d}"
        return ""

    def close(self):
        self.talk.close()


class Claude:
    """Claude Code, one process for the whole session (stream-json in and out)."""

    def __init__(self, state: Path, work: Path, proxy: str, n_ctx: int):
        binary = Path(shutil.which("claude")).resolve()
        cmd, env = boxed(state, work, [
            str(binary), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--allowedTools", "Read,Grep,Glob,Bash,Write,Edit"],
            {"CLAUDE_CONFIG_DIR": "/tmp/state/claude", "ANTHROPIC_BASE_URL": proxy, "ANTHROPIC_AUTH_TOKEN": "local",
             "ANTHROPIC_MODEL": MODEL, "ANTHROPIC_DEFAULT_HAIKU_MODEL": MODEL, "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(n_ctx),
             "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1"}, [binary])
        (state / "claude").mkdir()
        self.notes: list[str] = []
        self.talk = Talker(cmd, env, state / "stderr.log")

    def ask(self, text: str) -> str:
        self.talk.send({"type": "user", "message": {"role": "user", "content": text}})
        for e in self.talk.events(TURN_TIMEOUT):
            if e.get("type") == "system" and e.get("subtype") == "compact_boundary":
                self.notes.append("compacted " + json.dumps(e.get("compact_metadata")))
            elif e.get("type") == "result":
                return str(e.get("result") or f"[error] {e.get('subtype')}")
        return ""

    def close(self):
        self.talk.close()


class Hermes:
    """Hermes Agent, resumed for each question: its one-shot mode has no way to stay open."""

    def __init__(self, state: Path, work: Path, proxy: str, n_ctx: int):
        self.state, self.work, self.session = state, work, None
        self.notes: list[str] = []
        (state / "hermes").mkdir()
        (state / "hermes/config.yaml").write_text(json.dumps({  # JSON is YAML; what is not here is its default
            "model": {"default": MODEL, "provider": "custom", "base_url": proxy + "/v1", "api_key": "local", "context_length": n_ctx}}))
        self.root = HOME / ".hermes"
        self.run(["--version"], "")  # its first start in a new home installs what it needs: not a question's time

    def run(self, args: list[str], text: str) -> subprocess.CompletedProcess:
        cmd, env = boxed(self.state, self.work, [str(self.root / "hermes-agent/.hermes/bin/hermes"), *args],
                         {"HERMES_HOME": "/tmp/state/hermes"}, [],
                         [self.root / n for n in ("hermes-agent", "tools", "installs") if (self.root / n).is_dir()])
        r = subprocess.run(cmd, env=env, input=text, capture_output=True, text=True, timeout=TURN_TIMEOUT)
        for name, said in (("stderr.log", r.stderr), ("stdout.log", r.stdout)):
            with (self.state / name).open("a") as f:
                f.write(said)
        return r

    def ask(self, text: str) -> str:
        args = ["chat", "-Q", "--format", "stream-json", "--query-file", "-"]
        if self.session:
            args += ["--resume", self.session]
        r = self.run(args, text)
        reply = ""
        for line in r.stdout.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            self.session = e.get("session_id") or self.session
            if e.get("type") == "result":
                reply = str(e.get("result") or e.get("text") or e.get("error") or "")
        return reply or f"[error] exit {r.returncode}: {r.stderr[-300:]}"

    def close(self):
        pass


CODE = {"now": REPO, "before": REPO}  # --code, --before: copies of DAEX, so that editing it does not change a run
ARMS = {
    "daex-extractive": lambda *a: Daex(*a, "extractive", code=CODE["now"]),
    "daex-before": lambda *a: Daex(*a, "extractive", code=CODE["before"]),  # another version of DAEX, to compare
    "daex-summary": lambda *a: Daex(*a, "summary", code=CODE["now"]),
    # The same, let fill the window as the others do: is it the budget that saves, or the trimming?
    "daex-wide": lambda *a: Daex(*a, "extractive", a[3], CODE["now"]),
    "hermes": Hermes,
    "claude": Claude,
}


# ---------------------------------------------------------------- a session
def run_session(arm: str, upstream: str, limit: int, keep: Path | None, kind: str = "same", seed: int = 11) -> dict:
    n_ctx = int(get(upstream + "/props")["default_generation_settings"]["n_ctx"])
    tmp = Path(tempfile.mkdtemp(prefix=f"cb-{arm}-"))
    state, work = tmp / "state", tmp / "work"
    state.mkdir()
    work.mkdir()
    asked = SETS[kind](build(work, seed))[:limit or None]
    proxy = Proxy(upstream)
    started, answers = time.time(), []
    harness = ARMS[arm](state, work, proxy.url, n_ctx)
    try:
        for i, q in enumerate(asked):
            proxy.question, first, t = i, len(proxy.calls), time.time()
            try:
                reply = harness.ask(q["q"])
            except (TimeoutError, subprocess.TimeoutExpired, RuntimeError, OSError) as exc:
                reply = f"[error] {exc!r}"
            calls = proxy.calls[first:]
            made = work / q["file"] if "file" in q else None
            text = made.read_text(errors="replace") if made and made.is_file() else "" if made else reply
            answers.append({"q": i, "kind": q["kind"], "fresh": q.get("fresh", False), "ok": right(text, q["want"]), "asked": q["q"], "want": q["want"], "reply": text[-1500:],
                            "calls": len(calls), "seconds": round(time.time() - t, 1)})
            print(f"  {arm:<16} {i:>2} {q['kind']:<7} {'ok' if answers[-1]['ok'] else 'NO':<3} calls {len(calls):>2} "
                  f"prompt {max((c['prompt'] for c in calls), default=0):>7} {answers[-1]['seconds']:>6}s", flush=True)
            if isinstance(harness, (Daex, Claude)) and harness.talk.proc.poll() is not None:
                break
    finally:
        harness.close()
        proxy.server.shutdown()
    if keep:
        shutil.copytree(state, keep / f"{tmp.name}", symlinks=True, dirs_exist_ok=True,
                        ignore=lambda d, names: [n for n in names if n.endswith(".sock") or n in ("installs", "cache", "node_modules")])
    shutil.rmtree(tmp, ignore_errors=True)
    return {"arm": arm, "set": kind, "seed": seed, "n_ctx": n_ctx, "asked": len(asked), "answers": answers, "calls": proxy.calls, "notes": harness.notes,
            "seconds": round(time.time() - started, 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--arms", default=",".join(ARMS))
    run.add_argument("--repeats", type=int, default=1)
    run.add_argument("--set", default="same", help="same, mixed, or both by turns: " + ", ".join(SETS))
    run.add_argument("--seed", type=int, default=11, help="of the first round's documents; the next round's is one higher")
    run.add_argument("--code", type=Path, default=REPO, help="the DAEX to run")
    run.add_argument("--before", type=Path, default=REPO, help="the DAEX the daex-before arm runs")
    run.add_argument("--questions", type=int, default=0, help="only the first N")
    run.add_argument("--upstream", default="http://127.0.0.1:8080")
    run.add_argument("--keep", type=Path, help="keep each harness's state and logs here")
    run.add_argument("--out", type=Path, default=HERE / "results/context.jsonl")
    show = sub.add_parser("summary")
    show.add_argument("path", type=Path)
    a = ap.parse_args()
    if a.cmd == "summary":
        from context_report import summary
        return summary(a.path)
    arms, sets = a.arms.split(","), a.set.split(",")
    CODE.update(now=a.code.resolve(), before=a.before.resolve())
    for rep in range(a.repeats):
        for arm in arms[rep % len(arms):] + arms[:rep % len(arms)]:  # not always the same one first
            kind, seed = sets[rep % len(sets)], a.seed + rep
            print(f"[{rep}] {arm} {kind} {seed}", flush=True)
            row = run_session(arm, a.upstream.rstrip("/"), a.questions, a.keep, kind, seed)
            row["repeat"] = rep
            with a.out.open("a") as f:
                f.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()
