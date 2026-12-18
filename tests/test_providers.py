"""The model providers (providers.py): the OpenAI-compatible and Anthropic adapters, against
fake servers, and the agent running on Claude through the config.

    python -m unittest tests.test_providers

No test here calls a paid API: the Anthropic server is a fake that answers like the Messages API.
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

import providers  # noqa: E402
from harness import Agent, Memory, Tool  # noqa: E402
from test_protocol import FakeModel, of, reply  # noqa: E402


def message(*blocks, stop="end_turn", usage=None):
    """One scripted Messages API answer."""
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "content": list(blocks), "stop_reason": stop,
            "usage": usage or {"input_tokens": 50, "output_tokens": 7,
                               "cache_read_input_tokens": 400, "cache_creation_input_tokens": 30}}


def text(t):
    return {"type": "text", "text": t}


def thinking(sig):
    return {"type": "thinking", "thinking": "", "signature": sig}


def tool_use(id_, name, input_=None):
    return {"type": "tool_use", "id": id_, "name": name, "input": input_ or {}}


class FakeAnthropic:
    """Answers POST /v1/messages from a script; GET /v1/models/{id} and /v1/models.
    A scripted item is a body (200), or (status, body, headers) for an error."""

    def __init__(self):
        self.script: list = []
        self.requests: list = []
        self.headers: list = []
        self.models = {"claude-sonnet-5-5": {"id": "claude-sonnet-5-5", "max_input_tokens": 1_000_000}}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, body, headers=None):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                fake.headers.append({k.lower(): v for k, v in self.headers.items()})
                if self.path.startswith("/v1/models/"):
                    m = fake.models.get(self.path.rsplit("/", 1)[1])
                    return self._send(200, m) if m else self._send(404, {"type": "error", "error": {
                        "type": "not_found_error", "message": "model not found"}})
                if self.path.startswith("/v1/models"):
                    return self._send(200, {"data": list(fake.models.values())})
                self._send(404, {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                fake.headers.append({k.lower(): v for k, v in self.headers.items()})
                item = fake.script.pop(0) if fake.script else message(text("(no script)"))
                if isinstance(item, tuple):
                    return self._send(*item)
                self._send(200, item)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "Read a file.",
                                           "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]


class AnthropicTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeAnthropic()
        self.p = providers.make({"kind": "anthropic", "url": self.fake.url, "key": "sk-ant-test",
                                 "model": "claude-sonnet-5-5", "name": "anthropic"})

    def tearDown(self):
        self.fake.close()

    def test_the_request_is_the_messages_api_s(self):
        self.fake.script = [message(text("Hello."))]
        r = self.p.chat([{"role": "system", "content": "Be brief."}, {"role": "user", "content": "hi"}],
                        TOOLS, temperature=0.7, max_tokens=4096)
        sent, headers = self.fake.requests[0], self.fake.headers[0]
        self.assertEqual((headers["x-api-key"], headers["anthropic-version"]), ("sk-ant-test", "2023-06-01"))
        self.assertNotIn("authorization", headers)
        self.assertEqual(sent["system"], "Be brief.")
        self.assertEqual(sent["messages"], [{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        self.assertEqual(sent["tools"], [{"name": "read_file", "description": "Read a file.",
                                          "input_schema": TOOLS[0]["function"]["parameters"]}])
        self.assertEqual(sent["cache_control"], {"type": "ephemeral"})
        self.assertGreaterEqual(sent["max_tokens"], 32_000)  # thinking shares it
        self.assertNotIn("temperature", sent)  # the caller passes None for Claude; this one did not
        self.assertEqual((r.content, r.finish_reason), ("Hello.", "stop"))
        # usage: input counts what was read from and written to the cache too
        self.assertEqual((r.prompt_tokens, r.completion_tokens), (480, 7))
        self.assertEqual(self.p.usage.as_dict(), {"input": 480, "cached": 400, "output": 7})

    def test_temperature_is_sent_only_when_asked(self):
        self.fake.script = [message(text("a"))]
        self.p.chat([{"role": "user", "content": "x"}], temperature=None)
        self.assertNotIn("temperature", self.fake.requests[0])

    def test_tool_calls_and_their_results_round_trip(self):
        self.fake.script = [message(thinking("sig-A"), text("Let me look."), tool_use("toolu_1", "read_file", {"path": "a"}),
                                    stop="tool_use")]
        r = self.p.chat([{"role": "user", "content": "read a"}], TOOLS)
        self.assertEqual(r.finish_reason, "tool_calls")
        self.assertEqual([(c.id, c.name, json.loads(c.arguments)) for c in r.tool_calls],
                         [("toolu_1", "read_file", {"path": "a"})])
        self.assertEqual(r.raw["anthropic"]["content"][0], thinking("sig-A"))
        # the harness keeps the reply in OpenAI form, with the raw reply beside it
        assistant = {"role": "assistant", "content": r.content, "_raw": r.raw,
                     "tool_calls": [{"id": "toolu_1", "type": "function",
                                     "function": {"name": "read_file", "arguments": r.tool_calls[0].arguments}}]}
        history = [{"role": "user", "content": "read a"}, assistant,
                   {"role": "tool", "tool_call_id": "toolu_1", "content": "contents of a"}]
        self.fake.script = [message(text("It says: contents of a."))]
        self.p.chat(history, TOOLS)
        sent = self.fake.requests[1]["messages"]
        # sent back exactly as returned: thinking in place, then the text, then the call
        self.assertEqual(sent[1], {"role": "assistant", "content": [
            thinking("sig-A"), text("Let me look."), tool_use("toolu_1", "read_file", {"path": "a"})]})
        self.assertEqual(sent[2], {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "contents of a"}]})

    def test_thinking_goes_back_only_while_what_came_before_is_unchanged(self):
        system = {"role": "system", "content": "No project is open."}
        self.fake.script = [message(thinking("sig-A"), tool_use("toolu_1", "open_project", {"name": "p"}), stop="tool_use")]
        first = self.p.chat([system, {"role": "user", "content": "open p"}], TOOLS)
        assistant = self._assistant(first)
        result = {"role": "tool", "tool_call_id": "toolu_1", "content": "Opened p."}
        # The tool opened a project: the system prompt changed under the thinking.
        changed = {"role": "system", "content": "The project p is open."}
        self.fake.script = [message(text("Done."))]
        self.p.chat([changed, {"role": "user", "content": "open p"}, assistant, result], TOOLS)
        sent = self.fake.requests[1]["messages"][1]["content"]
        self.assertEqual([b["type"] for b in sent], ["tool_use"])  # the call stays, its thinking goes
        # unchanged, it goes back
        self.fake.script = [message(text("Done."))]
        self.p.chat([system, {"role": "user", "content": "open p"}, assistant, result], TOOLS)
        self.assertEqual([b["type"] for b in self.fake.requests[2]["messages"][1]["content"]],
                         ["thinking", "tool_use"])

    def test_the_oldest_thinking_may_be_left_out_never_one_in_between(self):
        u = {"role": "user", "content": "go"}
        self.fake.script = [message(thinking("s1"), tool_use("t1", "read_file"), stop="tool_use")]
        a1 = self._assistant(self.p.chat([u], TOOLS))
        r1 = {"role": "tool", "tool_call_id": "t1", "content": "one"}
        self.fake.script = [message(thinking("s2"), tool_use("t2", "read_file"), stop="tool_use")]
        a2 = self._assistant(self.p.chat([u, a1, r1], TOOLS))
        self.assertEqual(a2["_raw"]["anthropic"]["after"], "s1")  # what it followed
        r2 = {"role": "tool", "tool_call_id": "t2", "content": "two"}
        self.fake.script = [message(text("end"))]
        self.p.chat([u, a1, r1, a2, r2], TOOLS)
        kinds = [[b["type"] for b in m["content"]] for m in self.fake.requests[-1]["messages"]]
        self.assertEqual(kinds[1], ["thinking", "tool_use"])
        self.assertEqual(kinds[3], ["thinking", "tool_use"])
        # The first result was shortened later (the harness stubs old output): the thinking after
        # it is about something else now, and the one before stays good on its own.
        r1_short = {**r1, "content": "[shortened]"}
        self.fake.script = [message(text("end"))]
        self.p.chat([u, a1, r1_short, a2, r2], TOOLS)
        kinds = [[b["type"] for b in m["content"]] for m in self.fake.requests[-1]["messages"]]
        # a2's thinking is out; a1's is now the newest kept, which is allowed
        self.assertEqual(kinds[3], ["tool_use"])
        self.assertEqual(kinds[1], ["thinking", "tool_use"])
        # The other way round: the newest kept, an older one whose prefix changed must not come back
        u2 = {"role": "user", "content": "go!"}  # the first message changed: everything after is stale
        self.fake.script = [message(text("end"))]
        self.p.chat([u2, a1, r1, a2, r2], TOOLS)
        kinds = [[b["type"] for b in m["content"]] for m in self.fake.requests[-1]["messages"]]
        self.assertEqual((kinds[1], kinds[3]), (["tool_use"], ["tool_use"]))

    def test_a_kept_block_must_follow_the_one_it_was_made_after(self):
        u = {"role": "user", "content": "go"}
        r = lambda i: {"role": "tool", "tool_call_id": f"t{i}", "content": str(i)}  # noqa: E731

        def assistant(i, sig, after, prefix_of):
            _, _, prints = providers.convert(prefix_of, TOOLS)
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": f"t{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
                "_raw": {"anthropic": {"content": [thinking(sig), tool_use(f"t{i}", "read_file")],
                                       "prefix": prints[-1], "after": after}}}
        a1 = assistant(1, "s1", None, [u])
        # a2 was made when a1's thinking had been left out (it followed none): a1's may not
        # come back before it now.
        a2 = assistant(2, "s2", None, [u, a1, r(1)])
        _, out, _ = providers.convert([u, a1, r(1), a2, r(2)], TOOLS)
        self.assertEqual([[b["type"] for b in m["content"]] for m in out if m["role"] == "assistant"],
                         [["tool_use"], ["thinking", "tool_use"]])
        # made after s1: both go back
        a2 = assistant(2, "s2", "s1", [u, a1, r(1)])
        _, out, _ = providers.convert([u, a1, r(1), a2, r(2)], TOOLS)
        self.assertEqual([[b["type"] for b in m["content"]] for m in out if m["role"] == "assistant"],
                         [["thinking", "tool_use"], ["thinking", "tool_use"]])
        # a message the harness rewrote since (its text differs from the stored reply) is sent as
        # it is now, without thinking
        a2_changed = {**a2, "content": "edited"}
        _, out, _ = providers.convert([u, a1, r(1), a2_changed, r(2)], TOOLS)
        self.assertEqual([b["type"] for b in out[3]["content"]], ["text", "tool_use"])

    def test_a_refused_thinking_block_is_retried_without_thinking(self):
        u = {"role": "user", "content": "go"}
        self.fake.script = [message(thinking("s1"), tool_use("t1", "read_file"), stop="tool_use")]
        a1 = self._assistant(self.p.chat([u], TOOLS))
        r1 = {"role": "tool", "tool_call_id": "t1", "content": "one"}
        self.fake.script = [
            (400, {"type": "error", "error": {"type": "invalid_request_error",
                                              "message": "thinking block is bound to a different conversation"}}),
            message(text("fine"))]
        r = self.p.chat([u, a1, r1], TOOLS)
        self.assertEqual(r.content, "fine")
        self.assertEqual([b["type"] for b in self.fake.requests[-1]["messages"][1]["content"]], ["tool_use"])

    def test_rate_limits_are_waited_out_and_a_bad_key_is_not_retried(self):
        self.fake.script = [(429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}},
                             {"retry-after": "0"}), message(text("ok"))]
        self.assertEqual(self.p.chat([{"role": "user", "content": "x"}]).content, "ok")
        self.fake.script = [(401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})]
        with self.assertRaises(providers.ProviderError) as caught:
            self.p.chat([{"role": "user", "content": "x"}])
        self.assertEqual((caught.exception.kind, caught.exception.status), ("auth", 401))
        self.assertIn("invalid x-api-key", str(caught.exception))
        self.assertIsInstance(caught.exception, ConnectionError)  # the worker reports it as a model error
        self.assertEqual(len(self.fake.requests), 3)

    def test_no_key_says_how_to_add_one(self):
        p = providers.make({"kind": "anthropic", "url": self.fake.url, "key": None, "model": "claude-sonnet-5-5"})
        with self.assertRaises(providers.ProviderError) as caught:
            p.chat([{"role": "user", "content": "x"}])
        self.assertIn("no key", str(caught.exception))
        self.assertEqual(self.fake.requests, [])

    def test_what_comes_back_and_what_is_sent_when_shapes_differ(self):
        self.fake.script = [message(stop="max_tokens")]
        self.assertEqual(self.p.chat([{"role": "user", "content": "x"}]).finish_reason, "length")
        self.fake.script = [message(stop="refusal")]
        self.assertIn("declined", self.p.chat([{"role": "user", "content": "x"}]).content)
        # A conversation from a local model: an assistant first, ids Claude would refuse, a
        # result whose call was trimmed away, and llama.cpp's reasoning field.
        self.fake.script = [message(text("ok"))]
        self.p.chat([
            {"role": "assistant", "content": "earlier answer", "reasoning_content": "hmm"},
            {"role": "user", "content": "and now?"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call:0", "type": "function", "function": {"name": "read_file", "arguments": "{bad json"}}]},
            {"role": "tool", "tool_call_id": "call:0", "content": "x"},
            {"role": "tool", "tool_call_id": "gone", "content": "orphan"},
            {"role": "user", "content": "go on"}], TOOLS)
        sent = self.fake.requests[-1]["messages"]
        self.assertEqual(sent[0]["role"], "user")  # it starts with the user
        roles = [m["role"] for m in sent]
        self.assertTrue(all(a != b for a, b in zip(roles, roles[1:])), roles)  # alternating
        call = sent[3]["content"][0]
        self.assertEqual((call["id"], call["input"]), ("call_0", {}))
        results = sent[4]["content"]
        self.assertEqual(results[0], {"type": "tool_result", "tool_use_id": "call_0", "content": "x"})
        self.assertEqual([b["type"] for b in results], ["tool_result", "text", "text"])  # results first
        self.assertNotIn("reasoning_content", json.dumps(sent))

    def test_context_size_from_the_models_api_or_what_is_known(self):
        self.assertEqual(self.p.context_size(), 1_000_000)
        old = providers.make({"kind": "anthropic", "url": self.fake.url, "key": "k", "model": "claude-haiku-4-5"})
        self.assertEqual(old.context_size(), 200_000)  # not listed here: known by its name
        set_ = providers.make({"kind": "anthropic", "url": self.fake.url, "key": "k", "model": "x", "context": 5000})
        self.assertEqual(set_.context_size(), 5000)
        self.assertEqual(self.p.models(), ["claude-sonnet-5-5"])

    def _assistant(self, r):
        m = {"role": "assistant", "content": r.content, "_raw": r.raw}
        if r.tool_calls:
            m["tool_calls"] = [{"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                               for c in r.tool_calls]
        return m


class OpenAITest(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()

    def tearDown(self):
        self.model.close()

    def test_private_fields_are_never_sent_and_reasoning_only_where_wanted(self):
        history = [{"role": "user", "content": "x"},
                   {"role": "assistant", "content": "y", "reasoning_content": "thought", "_raw": {"anthropic": {}}},
                   {"role": "user", "content": "z"}]
        local = providers.make({"kind": "openai", "url": self.model.endpoint, "model": "m"})
        self.model.script = [reply("a")]
        local.chat(history)
        sent = self.model.requests[-1]["messages"][1]
        self.assertEqual(sent, {"role": "assistant", "content": "y", "reasoning_content": "thought"})
        hosted = providers.make({"kind": "openai", "url": self.model.endpoint, "model": "m", "key": "sk",
                                 "sendReasoning": False})
        self.model.script = [reply("a")]
        hosted.chat(history)
        self.assertEqual(self.model.requests[-1]["messages"][1], {"role": "assistant", "content": "y"})
        self.assertEqual(self.model.headers[-1]["authorization"], "Bearer sk")
        self.assertEqual(self.model.requests[-1]["model"], "m")

    def test_servers_that_answer_a_little_differently(self):
        p = providers.make({"kind": "openai", "url": self.model.endpoint})
        delay, body = reply(calls=[("read_file", {"path": "a"})])
        body["choices"][0]["finish_reason"] = "stop"  # some say stop for a tool call
        del body["usage"]
        self.model.script = [(0, body)]
        r = p.chat([{"role": "user", "content": "x"}], TOOLS)
        self.assertEqual((r.finish_reason, r.prompt_tokens), ("tool_calls", 0))
        self.assertEqual(self.model.requests[-1]["model"], "local-model")  # llama.cpp ignores it

    def test_a_server_that_is_down(self):
        p = providers.make({"kind": "openai", "url": "http://127.0.0.1:9/v1"})
        with self.assertRaises(providers.ProviderError) as caught:
            p.chat([{"role": "user", "content": "x"}])
        self.assertIn("unreachable", str(caught.exception))  # the TUI's words for it key on this

    def test_a_server_that_refuses_long_replies_is_asked_for_shorter_ones(self):
        p = providers.make({"kind": "openai", "url": self.model.endpoint, "model": "m"})
        refuse = providers.ProviderError("max_tokens is too large: this model supports at most 8192 completion tokens", 400, False, "bad_request")
        real, sent = p._request, []

        def request(method, url, body, *rest, **kw):
            sent.append(body["max_tokens"])
            if body["max_tokens"] > 8192:
                raise refuse
            return real(method, url, body, *rest, **kw)
        p._request = request
        self.model.script = [reply("a"), reply("b")]
        self.assertEqual(p.chat([{"role": "user", "content": "x"}], max_tokens=16_384).content, "a")
        p.chat([{"role": "user", "content": "x"}], max_tokens=16_384)
        self.assertEqual(sent, [16_384, 4_096, 4_096])  # and it is remembered

    def test_context_from_llama_cpp_or_the_config(self):
        self.model.gets = {"/props": {"default_generation_settings": {"n_ctx": 8192}}}
        self.assertEqual(providers.make({"kind": "openai", "url": self.model.endpoint}).context_size(), 8192)
        self.assertEqual(providers.make({"kind": "openai", "url": self.model.endpoint, "context": 999}).context_size(), 999)
        self.model.gets = {"/v1/models": {"data": [{"id": "m", "context_length": 65536}]}}
        self.assertEqual(providers.make({"kind": "openai", "url": self.model.endpoint, "model": "m"}).context_size(), 65536)


class HarnessRawTest(unittest.TestCase):
    def test_the_raw_reply_is_kept_and_not_counted(self):
        fake = FakeAnthropic()
        try:
            p = providers.make({"kind": "anthropic", "url": fake.url, "key": "k", "model": "claude-sonnet-5-5"})
            fake.script = [message(thinking("S" * 4000), tool_use("t1", "noop"), stop="tool_use"),
                           message(text("done"))]
            agent = Agent(lambda m, t: p.chat(m, t, temperature=None),
                          tools=[Tool("noop", "Does nothing.", {"type": "object", "properties": {}}, lambda: "ok")],
                          memory=Memory(max_tokens=16_000))
            result = agent.run("go")
            self.assertEqual(result.reply, "done")
            kept = [m for m in agent.memory.messages if m.get("_raw")]
            self.assertEqual(len(kept), 1)
            # the 4,000-char signature is not counted against the budget
            self.assertLess(agent.memory.estimate(0), 1000)
            second = fake.requests[1]["messages"]
            self.assertEqual(second[1]["content"][0]["signature"], "S" * 4000)
        finally:
            fake.close()


class CutOffTest(unittest.TestCase):
    CUT = ("", "thinking on and on", [], "length", 10, 4096)

    def run_with(self, *replies, **more):
        from harness import Reply
        script, seen = [Reply(*r) for r in replies], []
        ran = []
        tool = Tool("noop", "Does nothing.", {"type": "object", "properties": {}}, lambda: ran.append(1) or "ok")
        agent = Agent(lambda m, t: (seen.append(list(m)), script.pop(0))[1], tools=[tool], memory=Memory(max_tokens=16_000), **more)
        return agent.run("write the plan"), agent, seen, ran

    def test_it_is_told_and_goes_on_in_smaller_parts(self):
        from harness import ToolCall
        step = ("", "", [ToolCall("c", "noop", "{}")], "tool_calls", 10, 5)
        half = ("", "", [ToolCall("c", "noop", '{"a": "hal')], "length", 10, 4096)
        result, agent, seen, ran = self.run_with(step, half, self.CUT, step, self.CUT, ("Done.", "", [], "stop", 10, 5))
        self.assertEqual((result.reply, result.done, len(ran)), ("Done.", True, 2))  # the half-written call was not run
        self.assertIn("4,096 tokens", seen[2][-1]["content"])
        self.assertEqual(seen[2][-1]["role"], "user")

    def test_it_gives_up_after_a_few_and_leaves_no_trace_of_them(self):
        result, agent, seen, _ = self.run_with(self.CUT, self.CUT, self.CUT)
        self.assertEqual((result.done, result.reason, len(seen)), (False, "length", 3))
        self.assertEqual(agent.memory.messages, [])
        result, _, seen, _ = self.run_with(self.CUT, self.CUT, max_turns=2)
        self.assertEqual((result.reason, len(seen)), ("length", 2))


class MemoryModelTest(unittest.TestCase):
    def test_summaries_go_to_the_memory_model_when_there_is_one(self):
        from harness import Reply
        asked = []

        def main(messages, tools):
            asked.append("main")
            return Reply("main's", "", [], "stop", 1, 1)

        def small(messages, tools):
            asked.append("small")
            return Reply("the summary", "", [], "stop", 1, 1)
        system = {"role": "system", "content": "s"}
        agent = Agent(main, memory=Memory(max_tokens=16_000), summarize_send=small)
        self.assertEqual(agent._summarize(system, []), "the summary")
        self.assertEqual(asked, ["small"])
        self.assertEqual(Agent(main, memory=Memory(max_tokens=16_000))._summarize(system, []), "main's")


class WorkerOnClaudeTest(unittest.TestCase):
    """The agent, run by the config on an Anthropic provider (the fake), with a tool loop."""

    def test_a_turn_on_claude(self):
        import subprocess
        import queue
        fake = FakeAnthropic()
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        try:
            env = {**os.environ, "XDG_CONFIG_HOME": str(base / "c"), "XDG_STATE_HOME": str(base / "s"),
                   "PYTHONDONTWRITEBYTECODE": "1"}
            proj = base / "proj"
            proj.mkdir()
            (proj / "notes.txt").write_text("the answer is 42\n")
            cfg = {"version": 2, "providers": {"anthropic": {"kind": "anthropic", "url": fake.url, "key": "env:DAEX_FAKE_KEY"}},
                   "models": {"main": {"provider": "anthropic", "model": "claude-sonnet-5-5"}, "embed": None},
                   "agent": {"temperature": 0.7}}
            (base / "cfg.json").write_text(json.dumps(cfg))
            env["DAEX_FAKE_KEY"] = "sk-from-env"
            fake.script = [message(thinking("sig-1"), tool_use("toolu_a", "read_file", {"path": "notes.txt"}), stop="tool_use"),
                           message(text("It is 42."))]
            proc = subprocess.Popen([sys.executable, "-u", str(REPO / "agent_stdio.py"), "--config", str(base / "cfg.json"),
                                     "--root", str(proj), "--projects", str(base / "projects.json")],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, env=env)
            lines: "queue.Queue[str]" = queue.Queue()
            threading.Thread(target=lambda: [lines.put(l) for l in proc.stdout], daemon=True).start()

            def until(test, timeout=20):
                end = time.time() + timeout
                while time.time() < end:
                    e = json.loads(lines.get(timeout=end - time.time()))
                    if test(e):
                        return e
                raise AssertionError("timed out")

            proc.stdin.write(json.dumps({"v": 1, "type": "hello", "data": {"surface": "text", "caps": {}}}) + "\n")
            proc.stdin.flush()
            hello = until(of("hello"))
            self.assertEqual(hello["data"]["model"], {"provider": "anthropic", "kind": "anthropic",
                                                      "model": "claude-sonnet-5-5", "local": True})
            proc.stdin.write(json.dumps({"v": 1, "type": "message.user", "data": {"text": "what is the answer?", "ref": 1}}) + "\n")
            proc.stdin.flush()
            final = until(of("message.final"))
            self.assertEqual(final["data"]["text"], "It is 42.")
            first, second = fake.requests
            self.assertEqual(fake.headers[-1]["x-api-key"], "sk-from-env")
            self.assertNotIn("temperature", first)
            self.assertIn("read_file", [t["name"] for t in first["tools"]])
            self.assertIn(str(proj), first["system"])
            # the tool ran, and its result went back with the thinking kept in place
            self.assertEqual(second["messages"][1]["content"][0], thinking("sig-1"))
            self.assertIn("the answer is 42", json.dumps(second["messages"][2]))
            proc.stdin.close()
            proc.wait(10)
            proc.stdout.close()
        finally:
            fake.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
