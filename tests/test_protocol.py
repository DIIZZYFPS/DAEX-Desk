"""The stdio bridge speaks the v1 event protocol: run it against a fake model, check every event.

    python -m unittest discover tests

Needs the `jsonschema` package. The fake model answers each request from a script, so no
model server is needed.
"""

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jsonschema

REPO = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((REPO / "schema/v1/events.json").read_text())


def validator(name: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator({**SCHEMA, "$ref": f"#/$defs/{name}"},
                                           format_checker=jsonschema.FormatChecker())


CORE, CLIENT = validator("core_event"), validator("client_event")


def reply(content="", calls=(), delay=0.0):
    """One scripted chat completion: text, or tool calls as (name, args) pairs."""
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = [
            {"id": f"call_{i}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}
            for i, (name, args) in enumerate(calls)
        ]
    return delay, {
        "choices": [{"message": message, "finish_reason": "tool_calls" if calls else "stop"}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10},
    }


class FakeModel:
    def __init__(self):
        self.script: list = []
        self.requests: list = []
        self.headers: list = []  # each request's headers, lowercased
        self.paths: list = []
        self.gets: dict[str, dict] = {}  # GET path -> JSON answer; none by default (404)
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                answer = model.gets.get(self.path)
                data = json.dumps(answer or {"error": "not found"}).encode()
                self.send_response(200 if answer is not None else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                model.requests.append(body)
                model.headers.append({k.lower(): v for k, v in self.headers.items()})
                model.paths.append(self.path)
                delay, answer = model.script.pop(0) if model.script else reply("(no script)")
                time.sleep(delay)
                if body.get("stream"):  # the reply's text as server-sent events, a word at a time
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for word in answer["choices"][0]["message"]["content"].split(" "):
                        chunk = {"choices": [{"delta": {"content": word + " "}}]}
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                        time.sleep(0.05)
                    self.wfile.write(b"data: [DONE]\n\n")
                    return
                data = json.dumps(answer).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the bridge stopped waiting

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()  # stop listening too, so requests are refused at once


class Bridge:
    def __init__(self, endpoint: str, root: Path | None, memory: Path | None = None, extra=(),
                 projects: Path | None = None):
        # The projects list of the test's own folder, never the user's. root None: no project.
        projects = projects or Path(root).parent / "projects.json"
        args = [sys.executable, "-u", str(REPO / "agent_stdio.py"),
                *(["--root", str(root)] if root else []),
                "--endpoint", endpoint, "--projects", str(projects), *extra]
        if memory:
            args += ["--memory", str(memory)]
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True,
                                     env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.events: list[dict] = []
        # Lines are read on a thread so `until` can give up instead of blocking forever.
        self.lines: "queue.Queue[str]" = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put("")

    def send(self, kind: str, **data) -> None:
        event = {"v": 1, "type": kind, "data": data}
        CLIENT.validate(event)
        self.send_raw(json.dumps(event))

    def send_raw(self, line: str) -> None:
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def until(self, test, timeout=10.0) -> dict:
        """Read events until one passes `test`; every event read is checked against the schema."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                line = self.lines.get(timeout=max(0.01, deadline - time.time()))
            except queue.Empty:
                break
            if not line:
                raise AssertionError(f"the bridge exited; events so far: {self.events}")
            event = json.loads(line)
            CORE.validate(event)
            self.events.append(event)
            if test(event):
                return event
        raise AssertionError(f"timed out; events so far: {self.events}")

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=5)
        self.proc.stdout.close()


def of(event_type, **data):
    return lambda e: e["type"] == event_type and all(e["data"].get(k) == v for k, v in data.items())


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "project"
        self.root.mkdir()
        (self.root / "notes.txt").write_text("the answer is 42\n")
        self.bridge = Bridge(self.model.endpoint, self.root, Path(self.tmp.name) / "memory.json")

    def tearDown(self):
        self.bridge.proc.kill()
        self.bridge.proc.wait()
        for pipe in (self.bridge.proc.stdin, self.bridge.proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        self.model.close()
        self.tmp.cleanup()

    def hello(self, markdown=False) -> dict:
        self.bridge.send("hello", surface="text", caps={"markdown": markdown, "streaming": "none"})
        return self.bridge.until(of("hello"))

    def test_hello_first(self):
        self.bridge.send("message.user", ref=1, text="too early")
        error = self.bridge.until(of("error"))
        self.assertEqual(error["data"]["code"], "protocol")
        ready = self.hello()
        self.assertEqual(ready["data"]["root"], str(self.root.resolve()))
        self.assertEqual(ready["data"]["restored"], 0)
        self.assertTrue(ready["stream"].startswith("session:s_"))

    def test_turn_with_a_tool(self):
        self.model.script = [reply(calls=[("read_file", {"path": "notes.txt"})]),
                             reply("It is 42.")]
        self.hello()
        self.bridge.send("message.user", ref=7, text="what is the answer?")
        final = self.bridge.until(of("message.final"))
        self.assertEqual(final["data"], {"turn": 1, "text": "It is 42.", "done": True,
                                         "reason": "answered", "turns": 2})
        echo = next(e for e in self.bridge.events if e["type"] == "message.user")
        self.assertEqual((echo["data"]["turn"], echo["data"]["ref"]), (1, 7))
        self.assertEqual(echo["actor"]["kind"], "user")
        kinds = [(e["type"], e["data"].get("kind")) for e in self.bridge.events]
        self.assertIn(("status", "tool"), kinds)
        tool = next(e for e in self.bridge.events if e["data"].get("kind") == "tool")
        self.assertEqual(tool["data"]["text"], "reading notes.txt")
        self.assertEqual(tool["data"]["turn"], 1)
        ids = [e["id"] for e in self.bridge.events if e["stream"] != "session:none"]
        self.assertEqual(ids, list(range(ids[0], ids[0] + len(ids))), "ids count up by one")

    def test_surface_picks_the_prompt(self):
        self.model.script = [reply("plain")]
        self.hello(markdown=False)
        self.bridge.send("message.user", ref=1, text="hi")
        self.bridge.until(of("message.final"))
        self.assertIn("small chat window", self.model.requests[0]["messages"][0]["content"])

    def test_markdown_surface_gets_no_brief(self):
        self.model.script = [reply("rich")]
        self.hello(markdown=True)
        self.bridge.send("message.user", ref=1, text="hi")
        self.bridge.until(of("message.final"))
        self.assertNotIn("small chat window", self.model.requests[0]["messages"][0]["content"])

    def test_messages_queue_behind_the_running_turn(self):
        self.model.script = [reply("first", delay=0.5), reply("second")]
        self.hello()
        self.bridge.send("message.user", ref=1, text="one")
        self.bridge.send("message.user", ref=2, text="two")
        self.bridge.until(of("message.final", turn=2))
        finals = [e["data"]["turn"] for e in self.bridge.events if e["type"] == "message.final"]
        self.assertEqual(finals, [1, 2])

    def test_stop_skips_the_queue(self):
        self.model.script = [reply("too late", delay=5), reply("after")]
        self.hello()
        self.bridge.send("message.user", ref=1, text="slow one")
        self.bridge.until(of("status", kind="thinking"))
        started = time.time()
        self.bridge.send("turn.control", action="stop", turn=1)
        stopped = self.bridge.until(of("error", code="stopped"))
        self.assertLess(time.time() - started, 2, "the stop did not wait for the model")
        self.assertEqual(stopped["data"]["turn"], 1)
        # The stopped question is forgotten: the next request does not carry it.
        self.bridge.send("message.user", ref=2, text="next")
        self.bridge.until(of("message.final", turn=2))
        texts = [m.get("content") for m in self.model.requests[-1]["messages"]]
        self.assertNotIn("slow one", texts)
        self.assertIn("next", texts)

    def test_stop_with_nothing_running_is_ignored(self):
        self.hello()
        self.bridge.send("turn.control", action="stop")
        self.model.script = [reply("fine")]
        self.bridge.send("message.user", ref=1, text="hi")
        final = self.bridge.until(of("message.final"))
        self.assertEqual(final["data"]["text"], "fine")
        self.assertFalse([e for e in self.bridge.events if e["type"] == "error"])

    def test_pause_is_not_supported_yet(self):
        self.hello()
        self.bridge.send("turn.control", action="pause")
        error = self.bridge.until(of("error"))
        self.assertEqual(error["data"]["code"], "unsupported")

    def test_bad_lines_are_rejected_not_fatal(self):
        self.hello()
        self.bridge.send_raw("not json")
        self.bridge.send_raw(json.dumps({"v": 2, "type": "hello", "data": {}}))
        self.bridge.send_raw(json.dumps({"v": 1, "type": "ask", "data": {}}))
        for _ in range(3):
            self.assertEqual(self.bridge.until(of("error"))["data"]["code"], "protocol")
        self.model.script = [reply("still here")]
        self.bridge.send("message.user", ref=1, text="hi")
        self.assertEqual(self.bridge.until(of("message.final"))["data"]["text"], "still here")

    def test_new_session_and_restore(self):
        self.model.script = [reply("remembered")]
        first = self.hello()
        self.bridge.send("message.user", ref=1, text="remember me")
        self.bridge.until(of("message.final"))
        self.bridge.close()
        # A new bridge on the same memory file continues the conversation.
        self.bridge = Bridge(self.model.endpoint, self.root, Path(self.tmp.name) / "memory.json")
        again = self.hello()
        self.assertEqual(again["data"]["restored"], 2)
        self.assertEqual(again["data"]["conversation"], first["data"]["conversation"])
        self.assertNotEqual(again["data"]["session"], first["data"]["session"])
        self.bridge.send("session.new")
        reset = self.bridge.until(of("session.reset"))
        self.assertNotEqual(reset["data"]["conversation"], first["data"]["conversation"])
        self.assertEqual(reset["scope"]["conversation"], reset["data"]["conversation"])

    def test_model_down_is_an_error_for_the_turn(self):
        self.model.close()
        self.hello()
        self.bridge.send("message.user", ref=3, text="hi")
        error = self.bridge.until(of("error"))
        self.assertEqual((error["data"]["code"], error["data"]["turn"]), ("model", 1))

    def test_a_queued_turn_can_be_stopped_before_it_starts(self):
        self.model.script = [reply("first", delay=1.0), reply("third")]
        self.hello()
        self.bridge.send("message.user", ref="a", text="one")
        self.bridge.send("message.user", ref="b", text="two")
        self.bridge.send("message.user", ref="c", text="three")
        self.bridge.until(of("message.user", ref="c"))
        self.bridge.send("turn.control", action="stop", turn=2)
        self.bridge.until(of("message.final", turn=3))
        ends = [(e["type"], e["data"]["turn"]) for e in self.bridge.events
                if e["type"] in ("message.final", "error")]
        self.assertEqual(ends, [("message.final", 1), ("error", 2), ("message.final", 3)])
        self.assertEqual(len(self.model.requests), 2, "the stopped turn never reached the model")

    def test_clients_cannot_choose_the_turn(self):
        self.model.script = [reply("ok")]
        self.hello()
        self.bridge.send_raw(json.dumps({"v": 1, "type": "message.user",
                                         "data": {"text": "hi", "_turn": 99, "turn": 50}}))
        self.assertEqual(self.bridge.until(of("message.final"))["data"]["turn"], 1)


if __name__ == "__main__":
    unittest.main()
