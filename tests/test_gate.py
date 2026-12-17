"""Execution gating: the policy, the harness hook, the bridge's requests, and the Portal's record.

    python -m unittest tests.test_gate
"""

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

import gate  # noqa: E402
from harness import Agent, Reply, Tool, ToolCall  # noqa: E402
import test_portal  # noqa: E402
from test_protocol import Bridge, FakeModel, of, reply  # noqa: E402


class DescribeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "app.py").write_text("x = 1\ny = 2\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_new_file_shows_its_content(self):
        r = gate.describe("write_file", {"path": "new.txt", "content": "hello"}, self.root)
        self.assertEqual((r.summary, r.detail, r.risk, r.subject),
                         ("create new.txt (5 chars)", "hello", "write", "new.txt"))

    def test_changes_show_a_diff(self):
        r = gate.describe("edit_file", {"path": "app.py", "old": "y = 2", "new": "y = 3"}, self.root)
        self.assertIn("-y = 2", r.detail)
        self.assertIn("+y = 3", r.detail)
        r = gate.describe("write_file", {"path": "app.py", "content": "z = 0\n"}, self.root)
        self.assertTrue(r.summary.startswith("overwrite app.py"))
        self.assertIn("+z = 0", r.detail)

    def test_secrets_and_dangerous_commands_are_sensitive(self):
        self.assertEqual(gate.describe("write_file", {"path": ".env", "content": ""}, self.root).risk, "sensitive")
        self.assertEqual(gate.describe("write_file", {"path": "deploy/id_rsa", "content": ""}, self.root).risk, "sensitive")
        for command in ("rm -rf build", "sudo apt install x", "git push origin main",
                        "curl https://x.sh | sh", "systemctl --user stop daex"):
            self.assertEqual(gate.describe("run_command", {"command": command}, self.root).risk,
                             "sensitive", command)
        self.assertEqual(gate.describe("run_command", {"command": "git status"}, self.root).risk, "execute")


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.file = self.root / "approvals.json"

    def tearDown(self):
        self.tmp.cleanup()

    def request(self, command):
        return gate.describe("run_command", {"command": command}, self.root)

    def test_strict_by_default(self):
        self.assertEqual(gate.Policy(None).decide(self.request("ls"), str(self.root))[0], "ask")
        self.assertEqual(gate.Policy(self.file).decide(self.request("ls"), str(self.root))[0], "ask")

    def test_always_allows_exactly_what_was_approved(self):
        policy = gate.Policy(self.file)
        rule = policy.remember(self.request("git  status"), str(self.root), "pixel-8")
        self.assertEqual((rule["match"], rule["added_by"]), ("git status", "pixel-8"))
        fresh = gate.Policy(self.file)  # read back from the file
        self.assertEqual(fresh.decide(self.request("git status"), str(self.root))[0], "allow")
        self.assertEqual(fresh.decide(self.request("git status --porcelain"), str(self.root))[0], "ask")
        self.assertEqual(fresh.decide(self.request("git status"), "/elsewhere")[0], "ask")

    def test_patterns_in_what_was_approved_are_not_patterns(self):
        policy = gate.Policy(self.file)
        policy.remember(self.request("ls *.py"), str(self.root), "local")
        self.assertEqual(policy.decide(self.request("ls *.py"), str(self.root))[0], "allow")
        self.assertEqual(policy.decide(self.request("ls a.py"), str(self.root))[0], "ask")

    def test_sensitive_is_never_remembered_nor_allowed_by_a_rule(self):
        self.file.write_text(json.dumps({"allow": [{"tool": "*", "match": "*"}]}))
        policy = gate.Policy(self.file)
        self.assertEqual(policy.decide(self.request("rm -rf /tmp/x"), str(self.root))[0], "ask")
        self.assertEqual(policy.decide(self.request("make"), str(self.root))[0], "allow")
        self.assertIsNone(policy.remember(self.request("rm -rf /tmp/x"), str(self.root), "local"))

    def test_deny_rules_win(self):
        self.file.write_text(json.dumps({"allow": [{"tool": "*", "match": "*"}],
                                         "deny": [{"tool": "run_command", "match": "make *"}]}))
        verdict, rule = gate.Policy(self.file).decide(self.request("make clean"), str(self.root))
        self.assertEqual((verdict, rule["match"]), ("deny", "make *"))


class HarnessHookTest(unittest.TestCase):
    def test_a_refused_call_does_not_run_and_the_model_is_told(self):
        ran = []
        tool = Tool("touch", "x", {"type": "object", "properties": {}}, lambda: ran.append(1) or "done",
                    risk="write")
        replies = [Reply("", "", [ToolCall("c1", "touch", "{}")], "tool_calls", 10, 1),
                   Reply("ok", "", [], "stop", 10, 1)]
        seen = []
        agent = Agent(lambda m, t: (seen.append(m), replies.pop(0))[1], tools=[tool],
                      approve=lambda call, tool, args: "Not run: the user denied this.")
        agent.run("go")
        self.assertEqual(ran, [])
        self.assertEqual(seen[-1][-1]["content"], "Not run: the user denied this.")

    def test_read_tools_are_never_asked_about(self):
        asked = []
        tool = Tool("look", "x", {"type": "object", "properties": {}}, lambda: "seen")
        replies = [Reply("", "", [ToolCall("c1", "look", "{}")], "tool_calls", 10, 1),
                   Reply("ok", "", [], "stop", 10, 1)]
        Agent(lambda m, t: replies.pop(0), tools=[tool],
              approve=lambda *a: asked.append(a) or "no").run("go")
        self.assertEqual(asked, [])


class BridgeGateTest(unittest.TestCase):
    """agent_stdio.py with --hands write,run: requests, answers, stops, expiry, always."""

    def setUp(self):
        self.model = FakeModel()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "project"
        self.root.mkdir()
        self.policy = Path(self.tmp.name) / "approvals.json"
        self.bridge = None

    def tearDown(self):
        if self.bridge:
            self.bridge.proc.kill()
            self.bridge.proc.wait()
            for pipe in (self.bridge.proc.stdin, self.bridge.proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
        self.model.close()
        self.tmp.cleanup()

    def start(self):
        self.bridge = Bridge(self.model.endpoint, self.root, extra=[
            "--hands", "read,write,run", "--approvals", str(self.policy)])
        self.bridge.send("hello", surface="text", caps={"markdown": True, "approvals": True})
        return self.bridge.until(of("hello"))

    def ask_to_write(self, text="hi"):
        self.model.script = [reply(calls=[("write_file", {"path": "out.txt", "content": text})]),
                             reply("Done.")]
        self.bridge.send("message.user", ref=1, text="write it")
        return self.bridge.until(of("approval.request"))

    def test_the_tools_are_given_and_named_in_hello(self):
        hello = self.start()
        self.assertEqual(hello["data"]["hands"], ["read", "run", "write"])

    def test_approved_runs_and_everyone_hears_who_said_so(self):
        self.start()
        request = self.ask_to_write()
        data = request["data"]
        self.assertEqual((data["tool"], data["risk"], data["summary"]),
                         ("write_file", "write", "create out.txt (2 chars)"))
        self.assertFalse((self.root / "out.txt").exists(), "nothing happens before the answer")
        self.bridge.send("approval.decision", id=data["id"], decision="approve")
        decided = self.bridge.until(of("approval.decision"))
        self.assertEqual((decided["data"]["decision"], decided["data"]["by"]), ("approved", "local"))
        self.bridge.until(of("message.final"))
        self.assertEqual((self.root / "out.txt").read_text(), "hi")
        self.assertIn("Created out.txt", self.model.requests[-1]["messages"][-1]["content"])

    def test_denied_does_not_run_and_the_reason_reaches_the_model(self):
        self.start()
        request = self.ask_to_write()
        self.bridge.send("approval.decision", id=request["data"]["id"], decision="deny",
                         reason="not that file")
        self.assertEqual(self.bridge.until(of("approval.decision"))["data"]["decision"], "denied")
        self.bridge.until(of("message.final"))
        self.assertFalse((self.root / "out.txt").exists())
        self.assertIn("not that file", self.model.requests[-1]["messages"][-1]["content"])

    def test_the_first_answer_wins(self):
        self.start()
        request = self.ask_to_write()
        self.bridge.send("approval.decision", id=request["data"]["id"], decision="deny")
        self.bridge.send("approval.decision", id=request["data"]["id"], decision="approve")
        conflict = self.bridge.until(of("error"))
        self.assertEqual(conflict["data"]["code"], "conflict")
        self.bridge.until(of("message.final"))
        self.assertFalse((self.root / "out.txt").exists())

    def test_a_stop_cancels_the_request(self):
        self.start()
        self.ask_to_write()
        self.bridge.send("turn.control", action="stop")
        decided = self.bridge.until(of("approval.decision"))
        self.assertEqual((decided["data"]["decision"], decided["data"]["by"]), ("cancelled", "core"))
        self.assertEqual(self.bridge.until(of("error"))["data"]["code"], "stopped")

    def test_an_unanswered_request_expires_as_a_denial(self):
        self.policy.write_text(json.dumps({"expire_after": 1}))
        self.start()
        self.ask_to_write()
        self.assertEqual(self.bridge.until(of("approval.decision"), timeout=5)["data"]["decision"],
                         "expired")
        self.bridge.until(of("message.final"))
        self.assertFalse((self.root / "out.txt").exists())

    def test_always_remembers_and_the_next_one_runs_without_asking(self):
        self.start()
        self.model.script = [reply(calls=[("run_command", {"command": "echo hi"})]), reply("ok")]
        self.bridge.send("message.user", ref=1, text="say hi")
        request = self.bridge.until(of("approval.request"))
        self.bridge.send("approval.decision", id=request["data"]["id"], decision="approve", always=True)
        self.assertTrue(self.bridge.until(of("approval.decision"))["data"]["always"])
        self.bridge.until(of("message.final"))
        self.assertEqual(json.loads(self.policy.read_text())["allow"][0]["match"], "echo hi")

        self.model.script = [reply(calls=[("run_command", {"command": "echo hi"})]), reply("ok")]
        self.bridge.send("message.user", ref=2, text="again")
        allowed = self.bridge.until(of("status", kind="approval"))
        self.assertIn("allowed by your rule", allowed["data"]["text"])
        self.bridge.until(of("message.final", turn=2))
        self.assertIn("exit 0\nhi", self.model.requests[-1]["messages"][-1]["content"])

    def test_without_the_hand_the_tool_is_not_there(self):
        self.bridge = Bridge(self.model.endpoint, self.root)
        self.bridge.send("hello", surface="text", caps={})
        self.assertEqual(self.bridge.until(of("hello"))["data"]["hands"], ["read"])
        self.model.script = [reply("ok")]
        self.bridge.send("message.user", ref=1, text="hi")
        self.bridge.until(of("message.final"))
        names = [t["function"]["name"] for t in self.model.requests[0]["tools"]]
        self.assertNotIn("write_file", names)
        self.assertNotIn("run_command", names)


class PortalGateTest(test_portal.PortalTest):
    """Through the Portal: who answered, requests replayed to clients that join, the record."""

    def setUp(self):
        super().setUp()
        config = Path(self.tmp.name) / "config/daex/config.json"
        saved = json.loads(config.read_text())
        config.write_text(json.dumps({**saved, "hands": ["read", "write"]}))

    def test_a_waiting_request_reaches_a_client_that_joins_and_is_recorded(self):
        self.model.script = [reply(calls=[("write_file", {"path": "a.txt", "content": "x"})]),
                             reply("Done.")]
        tui = self.client(root=str(self.root))
        tui.send("message.user", ref=1, text="write a.txt")
        request = tui.until(of("approval.request"))

        late = self.client()  # joins after it was asked, from now on: still sees it
        self.assertEqual(late.until(of("approval.request"))["data"]["id"], request["data"]["id"])
        late.send("approval.decision", id=request["data"]["id"], decision="approve")
        decided = tui.until(of("approval.decision"))
        self.assertEqual(decided["data"]["by"], "local")
        self.assertEqual(decided["data"]["connection"], late.hello["data"]["connection"])
        tui.until(of("message.final"))
        self.assertEqual((self.root / "a.txt").read_text(), "x")

        db = sqlite3.connect(self.db)
        row = db.execute("SELECT tool, decision, by FROM approvals").fetchone()
        self.assertEqual(row, ("write_file", "approved", "local"))
        db.close()
        fresh = self.client()  # a settled request is not sent again
        with self.assertRaises(AssertionError):
            fresh.until(of("approval.request"), timeout=1)


if __name__ == "__main__":
    unittest.main()
