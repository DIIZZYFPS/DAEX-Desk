"""Conversations that are not tied to a folder, the projects they open, and device pairing.

    python -m unittest tests.test_projects
"""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

import gate  # noqa: E402
import projects  # noqa: E402
import test_portal  # noqa: E402
from portal.auth import Caller, Refused  # noqa: E402
from portal.pairing import Pairing  # noqa: E402
from test_protocol import Bridge, FakeModel, of, reply  # noqa: E402
from websockets.sync.client import connect  # noqa: E402


class ProjectsListTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.file = base / "daex/projects.json"
        self.a, self.b = base / "Alpha Site", base / "beta"
        self.a.mkdir()
        self.b.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_find_remove(self):
        added = projects.add(self.a, path=self.file)
        self.assertEqual(added.name, "alpha-site")
        projects.add(self.b, "work", path=self.file)
        listed = projects.load(self.file)
        self.assertEqual([p.name for p in listed], ["alpha-site", "work"])
        self.assertEqual(projects.find("WORK", listed).root, str(self.b.resolve()))
        self.assertEqual(projects.find(str(self.a), listed).name, "alpha-site")
        with self.assertRaises(ValueError):
            projects.add(self.a, "work", path=self.file)  # the name is taken
        self.assertTrue(projects.remove("work", self.file))
        self.assertEqual([p.name for p in projects.load(self.file)], ["alpha-site"])

    def test_the_setup_folder_is_always_listed_and_gone_folders_are_not(self):
        self.file.parent.mkdir(parents=True)
        (self.file.parent / "config.json").write_text(json.dumps({"root": str(self.b)}))
        projects.add(self.a, path=self.file)
        (self.a / "x").touch()
        listed = projects.load(self.file)
        self.assertEqual([p.name for p in listed], ["beta", "alpha-site"])
        (self.a / "x").unlink()
        self.a.rmdir()
        self.assertEqual([p.name for p in projects.load(self.file)], ["beta"])

    def test_same_names_are_told_apart(self):
        other = Path(self.tmp.name) / "elsewhere" / "beta"
        other.mkdir(parents=True)
        projects.add(self.b, path=self.file)
        self.assertEqual(projects.add(other, path=self.file).name, "beta-2")


class WorkerProjectsTest(unittest.TestCase):
    """agent_stdio.py with no folder: it talks, then opens a project when the talk needs one."""

    def setUp(self):
        self.model = FakeModel()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.proj = base / "proj"
        self.proj.mkdir()
        (self.proj / "notes.txt").write_text("the answer is 42\n")
        self.list = base / "projects.json"
        projects.add(self.proj, "proj", path=self.list)
        self.bridge = Bridge(self.model.endpoint, None, projects=self.list)
        self.bridge.send("hello", surface="text", caps={"markdown": True})
        self.hello = self.bridge.until(of("hello"))

    def tearDown(self):
        self.bridge.proc.kill()
        self.bridge.proc.wait()
        for pipe in (self.bridge.proc.stdin, self.bridge.proc.stdout):
            pipe.close()
        self.model.close()
        self.tmp.cleanup()

    def tools(self, request):
        return [t["function"]["name"] for t in request["tools"]]

    def test_no_project_means_no_file_tools_and_the_list_in_hello(self):
        data = self.hello["data"]
        self.assertIsNone(data["root"])
        self.assertIsNone(data["project"])
        self.assertEqual(data["projects"], [{"name": "proj", "root": str(self.proj.resolve())}])
        self.model.script = [reply("Hi.")]
        self.bridge.send("message.user", ref=1, text="how are you?")
        self.bridge.until(of("message.final"))
        sent = self.model.requests[-1]
        self.assertNotIn("read_file", self.tools(sent))
        self.assertIn("open_project", self.tools(sent))
        self.assertIn("No project is open", sent["messages"][0]["content"])

    def test_the_agent_opens_a_project_and_reads_it_in_the_same_turn(self):
        self.model.script = [reply(calls=[("open_project", {"name": "proj"})]),
                             reply(calls=[("read_file", {"path": "notes.txt"})]),
                             reply("It is 42.")]
        self.bridge.send("message.user", ref=1, text="what is the answer in proj?")
        opened = self.bridge.until(of("session.project"))
        self.assertEqual((opened["data"]["project"], opened["data"]["by"]), ("proj", "agent"))
        self.bridge.until(of("message.final"))
        self.assertIn("read_file", self.tools(self.model.requests[1]))
        self.assertIn("the answer is 42", self.model.requests[2]["messages"][-1]["content"])
        self.assertIn(str(self.proj.resolve()), self.model.requests[2]["messages"][0]["content"])

    def test_a_folder_that_is_not_listed_is_opened_only_if_the_user_says_so(self):
        other = Path(self.tmp.name) / "Other Thing"
        other.mkdir()
        ask = reply(calls=[("open_project", {"folder": str(other)})])
        self.bridge.send("mode.set", mode="auto")
        self.model.script = [ask, reply("Not opened.")]
        self.bridge.send("message.user", ref=1, text="open it")
        asked = self.bridge.until(of("approval.request"))["data"]  # in auto too
        self.assertEqual((asked["tool"], asked["risk"], asked["summary"]), ("open_project", "sensitive", f"open the folder {other.resolve()}"))
        self.bridge.send("approval.decision", id=asked["id"], decision="approve", by="pixel")
        self.assertIn("only the machine itself", self.bridge.until(of("error"))["data"]["message"])
        self.bridge.send("approval.decision", id=asked["id"], decision="deny", by="pixel")
        self.bridge.until(of("message.final"))
        self.assertEqual([p.name for p in projects.load(self.list)], ["proj"])
        self.bridge.send("mode.set", mode="read")  # reading is what it is for
        self.model.script = [ask, reply("Open.")]
        self.bridge.send("message.user", ref=2, text="open it")
        asked = self.bridge.until(of("approval.request"))["data"]
        self.bridge.send("approval.decision", id=asked["id"], decision="approve", by="local")
        self.assertEqual(self.bridge.until(of("session.project"))["data"]["project"], "other-thing")
        self.bridge.until(of("message.final"))
        self.assertIn("read_file", self.tools(self.model.requests[-1]))
        self.model.script = [reply(calls=[("open_project", {"folder": f}) for f in ("/", "/nowhere/at/all", "some/where")]), reply("No.")]
        self.bridge.send("message.user", ref=3, text="and those")
        self.bridge.until(of("message.final"))
        said = [m["content"] for m in self.model.requests[-1]["messages"][-3:]]
        self.assertIn("the whole machine's", said[0])
        self.assertIn("no folder", said[1])
        self.assertIn("not a whole path", said[2])

    def test_the_request_to_open_home_says_what_that_is(self):
        with mock.patch.dict(os.environ, {"HOME": self.tmp.name}):
            request = gate.describe("open_project", {"folder": str(Path(self.tmp.name).resolve())}, None)
            self.assertIn("your whole home folder", request.summary)
            self.assertIn("Do you trust", request.detail)
            self.assertTrue(projects.is_home("~"))
            self.assertTrue(projects.is_home("/", above=True))
            self.assertFalse(projects.is_home(self.tmp.name + "/x", above=True))

    def test_a_client_opens_and_closes_projects(self):
        self.bridge.send("project.open", project=str(self.proj), by="pixel")
        opened = self.bridge.until(of("session.project"))
        self.assertEqual((opened["data"]["project"], opened["data"]["by"]), ("proj", "pixel"))
        self.bridge.send("project.open", project=None)
        self.assertIsNone(self.bridge.until(of("session.project", project=None))["data"]["root"])
        self.bridge.send("project.open", project="/etc")
        self.assertIn("not one of your projects", self.bridge.until(of("error"))["data"]["message"])

    def test_a_client_closing_what_the_agent_closed_is_still_answered(self):
        # A client that missed the agent's change (it was away) still learns what is open.
        self.bridge.send("project.open", project="proj")
        self.bridge.until(of("session.project", project="proj"))
        self.model.script = [reply(calls=[("open_project", {"name": "none"})]), reply("Closed.")]
        self.bridge.send("message.user", ref=1, text="close it")
        self.assertEqual(self.bridge.until(of("session.project"))["data"]["by"], "agent")
        self.bridge.until(of("message.final"))
        self.bridge.send("project.open", project=None, by="local")
        again = self.bridge.until(of("session.project"))["data"]
        self.assertEqual((again["project"], again["by"]), (None, "local"))


class PairingTest(unittest.TestCase):
    def test_knocks_are_kept_once_denied_ones_rest_and_quiet_ones_go(self):
        now = [1000.0]
        p = Pairing(clock=lambda: now[0])
        self.assertIsNotNone(p.knock("pixel", "me@x", "100.1.1.1"))
        self.assertIsNone(p.knock("pixel", "me@x", "100.1.1.1"))  # asked again: not new
        self.assertEqual([k.node for k in p.pending()], ["pixel"])
        p.deny("pixel")
        self.assertIsNone(p.knock("pixel", "me@x", "100.1.1.1"))
        self.assertTrue(p.is_denied("Pixel"))
        now[0] += 3601
        self.assertIsNotNone(p.knock("pixel", "me@x", "100.1.1.1"))  # asks again after an hour
        now[0] += 601
        self.assertEqual([k.node for k in p.stale()], ["pixel"])
        self.assertEqual(p.pending(), [])


class FakeGate:
    """Local with the token; a tailnet device named by the X-Node header without it."""

    def __init__(self, token):
        self.token = token

    async def check(self, address, headers, query):
        node = headers.get("X-Node")
        if node:
            from portal.config import load_devices
            known = [d for d in load_devices() if d.node == node]
            if known:
                return Caller(known[0].name, set(known[0].may))
            raise Refused(403, f"{node} unknown", {"node": node, "login": "me@x", "address": "100.9.9.9"})
        if headers.get("Authorization") == f"Bearer {self.token}":
            return Caller("local", {"chat", "read", "approve"})
        raise Refused(401, "token")


class PortalProjectsTest(test_portal.PortalTest):
    """Through the Portal: one conversation, projects opened by name, devices let in by a key."""

    def test_the_folder_named_opens_as_a_project_and_others_open_by_name(self):
        other = Path(self.tmp.name) / "other"
        other.mkdir()
        projects.add(other, "other")
        tui = self.client(root=str(self.root))
        self.assertEqual(tui.hello["data"]["project"], "project")
        names = [p["name"] for p in tui.hello["data"]["projects"]]
        self.assertEqual(sorted(names), ["other", "project"])
        phone = self.client()  # follows the same conversation
        self.assertEqual(phone.hello["data"]["session"], tui.hello["data"]["session"])
        phone.send("project.open", project="other")
        opened = tui.until(of("session.project"))
        self.assertEqual((opened["data"]["project"], opened["data"]["by"]), ("other", "local"))
        phone.send("project.open", project="nothing-like-it")
        self.assertIn("no project called", phone.until(of("error"))["data"]["message"])
        # a client joining later is told what is open now
        self.assertEqual(self.client().hello["data"]["project"], "other")

    def test_with_no_folder_the_conversation_starts_with_no_project(self):
        (Path(self.tmp.name) / "config/daex/config.json").write_text(json.dumps(
            {"endpoint": self.model.endpoint, "budget": 16000, "maxTurns": 5}))
        c = self.client()
        self.assertIsNone(c.hello["data"]["root"])
        self.model.script = [reply("Hello.")]
        c.send("message.user", ref=1, text="hi")
        c.until(of("message.final"))
        self.assertIn("No project is open", self.model.requests[-1]["messages"][0]["content"])


class PortalPairingTest(unittest.TestCase):
    """A device that knocks is shown to this machine's clients, which let it in with one key."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME")}
        os.environ["XDG_CONFIG_HOME"] = str(base / "config")
        os.environ["XDG_STATE_HOME"] = str(base / "state")
        self.model = FakeModel()
        (base / "config/daex").mkdir(parents=True)
        (base / "config/daex/config.json").write_text(json.dumps(
            {"endpoint": self.model.endpoint, "budget": 16000, "maxTurns": 5}))
        from portal.config import local_token
        self.token = local_token()
        self.portal = test_portal.PortalProcess(base / "state/daex/portal.db", gate=FakeGate(self.token))
        self.clients = []

    def tearDown(self):
        for c in self.clients:
            c.close()
        self.portal.stop()
        self.model.close()
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    def knock(self, node="pixel"):
        from websockets.exceptions import InvalidStatus
        with self.assertRaises(InvalidStatus) as refused:
            connect(f"ws://127.0.0.1:{self.portal.port}/v1/stream",
                    additional_headers={"X-Node": node}, open_timeout=5)
        return refused.exception.response

    def local(self):
        c = test_portal.Client(self.portal.port, self.token)
        self.clients.append(c)
        return c

    def test_a_device_asks_and_is_let_in_with_a_key(self):
        tui = self.local()
        self.assertEqual(self.knock().status_code, 403)
        asked = tui.until(of("device.request"))
        self.assertEqual((asked["data"]["node"], asked["data"]["login"]), ("pixel", "me@x"))
        self.knock()  # it keeps knocking: asked once
        late = self.local()  # a window opened later is asked too
        late.until(of("device.request"))
        tui.send("device.decision", node="pixel", decision="allow", approve=True)
        decided = late.until(of("device.decision"))
        self.assertEqual((decided["data"]["decision"], decided["data"]["may"]),
                         ("allowed", ["chat", "read", "approve"]))
        from portal.config import load_devices
        self.assertEqual([(d.node, d.login) for d in load_devices()], [("pixel", "me@x")])
        # and now it connects
        phone = connect(f"ws://127.0.0.1:{self.portal.port}/v1/stream",
                        additional_headers={"X-Node": "pixel"}, open_timeout=5)
        phone.send(json.dumps({"v": 1, "type": "hello", "data": {"surface": "text", "caps": {}}}))
        self.assertEqual(json.loads(phone.recv(timeout=10))["type"], "hello")
        # a device opens listed projects only, never a folder by its path
        phone.send(json.dumps({"v": 1, "type": "project.open", "data": {"project": "/etc"}}))
        refused = json.loads(phone.recv(timeout=10))
        self.assertEqual(refused["type"], "error")
        self.assertIn("no project called /etc", refused["data"]["message"])
        phone.close()

    def phone(self, node="pixel", **hello):
        ws = connect(f"ws://127.0.0.1:{self.portal.port}/v1/stream", additional_headers={"X-Node": node}, open_timeout=5)
        ws.send(json.dumps({"v": 1, "type": "hello", "data": {"surface": "text", "caps": {}, **hello}}))
        self.assertEqual(json.loads(ws.recv(timeout=10))["type"], "hello")
        return ws

    def devices(self):
        import urllib.request
        request = urllib.request.Request(f"http://127.0.0.1:{self.portal.port}/v1/devices", headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(request, timeout=5) as r:
            return json.load(r)["devices"]

    def test_what_a_device_may_do_changes_at_once_and_removing_it_ends_its_connections(self):
        from websockets.exceptions import ConnectionClosed
        from portal.config import Device, save_devices
        save_devices([Device("pixel", "pixel", "me@x"), Device("other", "other", "me@x")])
        tui = self.local()
        one, two, other = self.phone(), self.phone(), self.phone("other")
        self.assertEqual({d["name"]: d["connected"] for d in self.devices()}, {"pixel": 2, "other": 1})

        def says(ws, kind, **data):
            ws.send(json.dumps({"v": 1, "type": kind, "data": data}))
            while (e := json.loads(ws.recv(timeout=10)))["type"] not in ("error", "session.mode"):
                pass
            if e["type"] == "session.mode" and kind != "mode.set":  # told to everyone
                return says(ws, kind, **data)
            return e
        self.assertIn("may not approve", says(one, "mode.set", mode="read")["data"]["message"])
        tui.send("device.set", name="pixel", may=["approve"])
        time.sleep(0.5)
        self.assertEqual(self.devices()[0]["may"], ["read", "approve"])
        self.assertEqual(says(one, "mode.set", mode="read")["type"], "session.mode")  # on the connection it has
        self.assertIn("may not chat", says(two, "message.user", text="hi")["data"]["message"])
        # a device changes nothing about devices, or names
        self.assertIn("only this machine", says(other, "device.set", name="other", may=["approve"])["data"]["message"])
        self.assertIn("only this machine", says(other, "session.rename", session="x", title="y")["data"]["message"])
        tui.send("device.set", name="pixel", may=["everything"])
        self.assertIn("a list of", tui.until(of("error"))["data"]["message"])
        tui.send("device.set", name="pixel", remove=True)
        for ws in (one, two):
            with self.assertRaises(ConnectionClosed) as closed:
                while True:
                    ws.recv(timeout=10)
            self.assertIn("removed", closed.exception.rcvd.reason)
        self.assertEqual([d["name"] for d in self.devices()], ["other"])
        self.assertIn("turned away", json.loads(self.knock().body)["error"])  # it does not come back by itself
        while says(other, "mode.set", mode="read")["data"].get("message") != "other may not approve":  # still here
            pass  # what it was told before comes first

    def test_a_session_can_be_called_something_else(self):
        import urllib.request
        tui = self.local()
        session = tui.hello["data"]["session"]
        title = lambda: next(s["title"] for s in json.load(urllib.request.urlopen(urllib.request.Request(  # noqa: E731
            f"http://127.0.0.1:{self.portal.port}/v1/sessions", headers={"Authorization": f"Bearer {self.token}"})))["sessions"] if s["session"] == session)
        tui.send("session.rename", session=session, title="  the   gate " + "x" * 200)
        time.sleep(0.3)
        self.assertEqual(title()[:9], "the gate ")
        self.assertEqual(len(title()), 80)
        self.model.script = [reply("ok")]
        tui.send("message.user", text="something else")
        tui.until(of("message.final"))
        self.assertEqual(title()[:9], "the gate ")  # its first question does not undo it
        tui.send("session.rename", session=session, title=" ")
        self.assertIn("needs a title", tui.until(of("error"))["data"]["message"])

    def test_turned_away_it_is_not_asked_about_again(self):
        tui = self.local()
        self.knock()
        tui.until(of("device.request"))
        tui.send("device.decision", node="pixel", decision="deny")
        self.assertEqual(tui.until(of("device.decision"))["data"]["decision"], "denied")
        body = json.loads(self.knock().body)
        self.assertIn("turned away", body["error"])
        tui.send("device.decision", node="pixel", decision="allow")
        self.assertEqual(tui.until(of("error"))["data"]["code"], "conflict")


if __name__ == "__main__":
    unittest.main()
