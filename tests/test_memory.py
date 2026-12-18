"""Memory: the budget sized from the model, the conversation store, recall and compaction.

    python -m unittest tests.test_memory

A scripted model stands in for the server, so no model is needed.
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import harness  # noqa: E402
from harness import (  # noqa: E402
    MEMORY_HEADER, RECALL_HEADER, SUMMARY_HEADER, Agent, Memory, Reply, ToolCall,
    page_chars, size_budget, tool_output_chars,
)
from memory_store import Store, fts_query  # noqa: E402


def text(content: str, prompt_tokens: int = 100) -> Reply:
    return Reply(content, "", [], "stop", prompt_tokens, 10)


def call(name: str, **args) -> Reply:
    return Reply("", "", [ToolCall(f"c{time.monotonic_ns()}", name, json.dumps(args))],
                 "tool_calls", 100, 10)


class Script:
    """A send function answering from a list, recording every request."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list[list[dict]] = []

    def __call__(self, messages, tools):
        self.requests.append([dict(m) for m in messages])
        reply = self.replies.pop(0) if self.replies else text("(no script)")
        # About what a server would count, so the memory's calibration stays realistic.
        reply.prompt_tokens = len(json.dumps(messages) + json.dumps(tools)) // 4
        return reply


class BudgetTest(unittest.TestCase):
    def test_unknown_model_keeps_the_default(self):
        self.assertEqual(size_budget(None), 16_000)
        self.assertEqual(size_budget(None, wanted=32_000), 32_000)

    def test_a_big_context_is_capped_by_how_long_a_trim_takes(self):
        self.assertEqual(size_budget(131_072), 16_000)  # speed not measured yet
        self.assertEqual(size_budget(131_072, prefill_tps=1_000), 40_000)  # 20 s / 0.5
        self.assertEqual(size_budget(131_072, prefill_tps=200), 8_000)  # a CPU

    def test_a_small_context_leaves_room_for_the_reply(self):
        self.assertEqual(size_budget(8_192), 8_192 - 2_048 - 256)
        self.assertEqual(size_budget(8_192, wanted=32_000), 8_192 - 2_048 - 256)
        self.assertEqual(size_budget(131_072, prefill_tps=50_000), 131_072 - 16_384 - 256)
        self.assertEqual(size_budget(131_072, prefill_tps=50_000, reply=8_000), 131_072 - 8_000 - 256)  # maxOutput
        self.assertEqual(size_budget(32_768, prefill_tps=50_000), 32_768 - 4_096 - 256)

    def test_caps_scale_down_below_the_measured_budget_only(self):
        self.assertEqual((tool_output_chars(16_000), page_chars(16_000)), (1_500, 8_000))
        self.assertEqual((tool_output_chars(64_000), page_chars(64_000)), (1_500, 8_000))
        self.assertEqual((tool_output_chars(8_000), page_chars(8_000)), (1_000, 4_000))
        self.assertEqual((tool_output_chars(2_000), page_chars(2_000)), (1_000, 4_000))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "memory.db")

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()

    def test_turns_are_found_again_by_their_words(self):
        c = self.store.conversation("c1", "s1", "text", "/p")
        c.log_turn("Which worker crashed?", [("read_file", '{"path": "log"}', "worker-5 FATAL E4127")],
                   "worker-5 hit E4127 at 10:08.")
        c.log_turn("What is the retry limit?", [], "RETRY_LIMIT is 7.")
        hits = c.search("the FATAL error code", 5)
        self.assertTrue(hits)
        self.assertIn("E4127", hits[0].text)
        self.assertIn("RETRY_LIMIT", c.search("retry limit", 5)[0].text)
        self.assertEqual(self.store.conversations("/p")[0]["title"], "Which worker crashed?")

    def test_search_stays_in_its_conversation(self):
        self.store.conversation("c1", "s1").log_turn("q", [], "the password policy is strict")
        self.assertEqual(self.store.conversation("c2", "s2").search("password policy", 5), [])

    def test_global_notes_reach_every_conversation(self):
        a = self.store.conversation("c1", "s1")
        a.add_note("the user prefers short answers", everywhere=True)
        a.add_note("this project uses port 8795")
        b = self.store.conversation("c2", "s2")
        self.assertEqual(b.notes(), ["the user prefers short answers"])
        self.assertEqual(a.notes(), ["the user prefers short answers", "this project uses port 8795"])

    def test_summary_is_kept(self):
        self.store.conversation("c1").set_summary("Q: x\nA: y")
        self.store.conversation("c1").set_summary("Q: x\nA: z")
        self.assertEqual(self.store.conversation("c1").summary(), "Q: x\nA: z")

    def test_other_sessions_turns_are_news_once(self):
        text_session = self.store.conversation("c1", "s_text", "text")
        voice = self.store.conversation("c1", "s_voice", "voice")
        text_session.log_turn("where is the config?", [], "portal/config.py")
        news = voice.news()
        self.assertEqual(len(news), 1)
        self.assertIn("on text", news[0].text)
        self.assertEqual(voice.news(), [])
        self.assertEqual(text_session.news(), [])  # its own turns are not news to it

    def test_a_joining_session_gets_the_latest_exchanges(self):
        first = self.store.conversation("c1", "s1")
        for i in range(6):
            first.log_turn(f"question {i}", [], f"answer {i}")
        joined = self.store.conversation("c1", "s2").news()
        self.assertEqual([h.text.split("asked: ")[1].split("\n")[0] for h in joined],
                         ["question 3", "question 4", "question 5"])

    def test_queries_ignore_punctuation_and_filler(self):
        self.assertEqual(fts_query('What is "the" FATAL code?'), '"fatal" OR "code"')
        self.assertEqual(fts_query("?? the"), "")


class AgentMemoryTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "memory.db")

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()

    def agent(self, send, conversation="c1", session="s1", **memory):
        archive = self.store.conversation(conversation, session)
        return Agent(send, memory=Memory(archive=archive, **memory))

    def test_without_an_archive_nothing_changes(self):
        agent = Agent(Script(text("hi")))
        self.assertNotIn("recall", agent.tools)
        self.assertNotIn("everywhere", agent.tools["save_note"].parameters["properties"])
        self.assertEqual(agent.system, harness.SYSTEM_PROMPT)

    def test_turns_are_logged_and_a_new_session_recalls_them(self):
        send = Script(call("save_note", note="max_connections is 437"),
                      text("max_connections is 437, in config.ini."))
        self.agent(send).run("What is max_connections in config.ini?")
        later = Script(text("It was 437."))
        agent = self.agent(later, session="s2")
        agent.run("Remind me: what was max_connections?")
        sent = later.requests[0]
        self.assertTrue(sent[1]["content"].startswith(MEMORY_HEADER))  # the note, pinned
        self.assertIn("max_connections is 437", sent[1]["content"])
        recalled = [m for m in sent if str(m.get("content", "")).startswith(RECALL_HEADER)]
        self.assertEqual(len(recalled), 1)
        self.assertIn("437, in config.ini", recalled[0]["content"])

    def test_a_small_budget_still_recalls_the_best_hit(self):
        self.store.conversation("c1", "s0").log_turn(
            "Which port does the gateway use?", [], "The gateway listens on 7431. " + "detail " * 300)
        send = Script(text("7431"))
        self.agent(send, max_tokens=2_000).run("What port does the gateway use?")
        recalled = [m for m in send.requests[0] if str(m.get("content", "")).startswith(RECALL_HEADER)]
        self.assertEqual(len(recalled), 1)
        self.assertIn("7431", recalled[0]["content"])
        self.assertLess(len(recalled[0]["content"]), 1_400)

    def test_what_is_still_in_the_window_is_not_recalled(self):
        send = Script(text("RETRY_LIMIT is 7."), text("Still 7."))
        agent = self.agent(send)
        agent.run("What is RETRY_LIMIT?")
        agent.run("And RETRY_LIMIT again?")
        self.assertFalse(any(str(m.get("content", "")).startswith(RECALL_HEADER)
                             for m in send.requests[1]))

    def test_a_stopped_question_is_not_logged(self):
        def stop(messages, tools):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.agent(stop).run("anything?")
        self.assertEqual(self.store.conversation("c1").search("anything", 5), [])

    def fill(self, agent, script, turns=6):
        """Questions with big tool results, until the window has to be compacted."""
        for i in range(turns):
            script.replies += [call("echo", text=f"value{i} " + "x" * 3_000), text(f"answer {i}: value{i}")]
            agent.run(f"question {i}: what is value{i}?")

    def echo_agent(self, script, **memory):
        agent = self.agent(script, stub_after=None, **memory)  # so the window fills
        agent.tools["echo"] = harness.Tool("echo", "echo", {"type": "object", "properties": {
            "text": {"type": "string"}}}, lambda text: text)
        return agent

    def test_compaction_asks_the_cached_prompt_for_a_summary(self):
        script = Script()
        agent = self.echo_agent(script, max_tokens=3_000, compaction="summary")
        real = script.__call__

        def send(messages, tools):  # the summary request is answered with a summary
            if messages[-1]["content"].startswith("The older turns"):
                script.requests.append([dict(m) for m in messages])
                return text("Q0-Q3 asked for value0..value3; each was found by echo.",
                            len(json.dumps(messages)) // 4)
            return real(messages, tools)

        agent.send = send
        self.fill(agent, script)
        self.assertGreater(agent.memory.trims, 0)
        asks = [r for r in script.requests if r[-1]["content"].startswith("The older turns")]
        self.assertTrue(asks)
        before = next(i for i, r in enumerate(script.requests) if r is asks[0]) - 1
        # The summary request is the last request's prompt plus what came since, then the ask.
        self.assertEqual(asks[0][: len(script.requests[before])], script.requests[before])
        self.assertIn("value0..value3", agent.memory.messages[0]["content"])
        self.assertIn(SUMMARY_HEADER, agent.memory.messages[0]["content"])
        self.assertIn("value0..value3", self.store.conversation("c1").summary())

    def test_a_failed_summary_falls_back_to_the_dropped_questions(self):
        script = Script()
        agent = self.echo_agent(script, max_tokens=3_000, compaction="summary")
        real = script.__call__
        agent.send = lambda m, t: (call("echo", text="no") if m[-1]["content"].startswith("The older")
                                   else real(m, t))
        self.fill(agent, script)
        block = agent.memory.messages[0]["content"]
        self.assertIn("Q: question 0", block)
        self.assertIn("A: answer 0: value0", block)

    def test_extractive_compaction_makes_no_extra_call(self):
        script = Script()
        agent = self.echo_agent(script, max_tokens=3_000, compaction="extractive")
        self.fill(agent, script)
        self.assertGreater(agent.memory.trims, 0)
        self.assertFalse(any(r[-1]["content"].startswith("The older") for r in script.requests))
        self.assertIn("Q: question 0", agent.memory.messages[0]["content"])
        self.assertEqual(sum(1 for m in agent.memory.messages
                             if str(m.get("content", "")).startswith(MEMORY_HEADER)), 1)

    def test_each_compaction_is_announced(self):
        script = Script()
        agent = self.echo_agent(script, max_tokens=3_000, compaction="extractive")
        notes: list[str] = []
        agent.on_memory = notes.append
        self.fill(agent, script)
        said = [n for n in notes if n.startswith(("compacted", "cleared", "shortened", "dropped"))]
        self.assertEqual(len(said), agent.memory.trims)
        self.assertTrue(any("compacted" in n and "into notes, full text kept" in n for n in said), said)

    def test_recall_tool_searches_the_archive(self):
        self.store.conversation("c1", "s0").log_turn("old question", [], "the deploy key is in vault/ops")
        script = Script(call("recall", query="deploy key"), text("vault/ops"))
        agent = self.agent(script)
        agent.run("hello")
        tool_result = script.requests[1][-1]
        self.assertEqual(tool_result["role"], "tool")
        self.assertIn("vault/ops", tool_result["content"])


class BridgeMemoryTest(unittest.TestCase):
    """agent_stdio.py with --store: the conversation outlives its sessions."""

    def setUp(self):
        from tests.test_protocol import FakeModel
        self.model = FakeModel()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "project"
        self.root.mkdir()
        self.db = Path(self.tmp.name) / "memory.db"
        self.bridges = []

    def tearDown(self):
        for bridge in self.bridges:
            bridge.proc.kill()
            bridge.proc.wait()
            for pipe in (bridge.proc.stdin, bridge.proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
        self.model.close()
        self.tmp.cleanup()

    def start(self, session: str, conversation: str = "c_1"):
        from tests.test_protocol import Bridge, of
        bridge = Bridge(self.model.endpoint, self.root, extra=[
            "--store", str(self.db), "--session", session, "--conversation", conversation])
        self.bridges.append(bridge)
        bridge.send("hello", surface="text", caps={"markdown": True})
        return bridge, bridge.until(of("hello")), of

    def test_a_new_session_of_the_conversation_knows_what_the_last_one_found(self):
        from tests.test_protocol import reply
        self.model.script = [reply(calls=[("save_note", {"note": "the deploy target is fly.io"})]),
                             reply("It deploys to fly.io.")]
        first, hello, of = self.start("s_1")
        self.assertEqual(hello["data"]["budget"], 16_000)  # the fake model has no /props
        first.send("message.user", ref=1, text="Where does it deploy?")
        first.until(of("message.final"))
        first.close()

        self.model.script = [reply("fly.io, as found before.")]
        second, _, of = self.start("s_2")
        second.send("message.user", ref=1, text="Remind me where it deploys")
        second.until(of("message.final"))
        prompt = json.dumps(self.model.requests[-1]["messages"])
        self.assertIn("the deploy target is fly.io", prompt)  # the note, pinned
        self.assertIn("It deploys to fly.io.", prompt)  # the earlier exchange, recalled
        self.assertIn("recall", json.dumps(self.model.requests[-1]["tools"]))

    def test_session_new_keeps_the_old_conversation(self):
        from tests.test_protocol import reply
        self.model.script = [reply("noted")]
        bridge, _, of = self.start("s_1")
        bridge.send("message.user", ref=1, text="The codename is BLUEBIRD")
        bridge.until(of("message.final"))
        bridge.send("session.new")
        reset = bridge.until(of("session.reset"))
        self.model.script = [reply("no idea")]
        bridge.send("message.user", ref=2, text="What is the codename BLUEBIRD about?")
        bridge.until(of("message.final"))
        self.assertNotIn("noted", json.dumps(self.model.requests[-1]["messages"]))  # scoped away
        bridge.close()
        store = Store(self.db)
        try:
            titles = [c["title"] for c in store.conversations()]
            self.assertIn("The codename is BLUEBIRD", titles)
            self.assertNotEqual(reset["data"]["conversation"], "c_1")
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
