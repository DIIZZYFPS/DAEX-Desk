"""The Portal: auth, sessions followed by several connections, the event log and replay.

    python -m unittest discover tests

Runs a real Portal (localhost only) with its config and state in a temporary folder, its
agents talking to the fake model from test_protocol.
"""

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import sys

from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

from test_protocol import CORE, FakeModel, of, reply  # noqa: E402


class PortalProcess:
    """The Portal in a thread of this process, on a free port."""

    def __init__(self, db: Path, gate=None):
        from portal import server
        self.port = None
        self._stop = None
        started = threading.Event()

        def ready(port, stop):
            self.port, self._stop = port, stop
            started.set()

        self.thread = threading.Thread(
            target=lambda: asyncio.run(server.run(0, local_only=True, db=db, ready=ready,
                                                  handle_signals=False, gate=gate)), daemon=True)
        self.thread.start()
        if not started.wait(10):
            raise RuntimeError("the Portal did not start")

    def stop(self):
        self._stop()
        self.thread.join(10)


class Client:
    def __init__(self, port: int, token: str | None, **hello):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.ws = connect(f"ws://127.0.0.1:{port}/v1/stream", additional_headers=headers,
                          open_timeout=5)
        self.events: list[dict] = []
        hello.setdefault("surface", "text")
        hello.setdefault("caps", {"markdown": False})
        self.send("hello", **hello)
        self.hello = self.until(of("hello"))

    def send(self, kind: str, **data):
        self.ws.send(json.dumps({"v": 1, "type": kind, "data": data}))

    def until(self, test, timeout=15.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                event = json.loads(self.ws.recv(timeout=max(0.01, deadline - time.time())))
            except TimeoutError:
                break
            CORE.validate(event)
            self.events.append(event)
            if test(event):
                return event
        raise AssertionError(f"timed out; events so far: {self.events}")

    def close(self):
        self.ws.close()


class PortalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME")}
        os.environ["XDG_CONFIG_HOME"] = str(base / "config")
        os.environ["XDG_STATE_HOME"] = str(base / "state")
        self.model = FakeModel()
        self.root = base / "project"
        self.root.mkdir()
        (self.root / "notes.txt").write_text("the answer is 42\n")
        (base / "config/daex").mkdir(parents=True)
        (base / "config/daex/config.json").write_text(json.dumps(
            {"root": str(self.root), "endpoint": self.model.endpoint, "budget": 16000, "maxTurns": 5}))
        from portal.config import local_token
        self.token = local_token()
        self.db = base / "state/daex/portal.db"
        self.portal = PortalProcess(self.db)
        self.clients: list[Client] = []

    def tearDown(self):
        for c in self.clients:
            try:
                c.close()
            except Exception:
                pass
        self.portal.stop()
        self.model.close()
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def client(self, token="__mine__", **hello) -> Client:
        c = Client(self.portal.port, self.token if token == "__mine__" else token, **hello)
        self.clients.append(c)
        return c

    def http(self, path, token=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        request = urllib.request.Request(f"http://127.0.0.1:{self.portal.port}{path}", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    # ---- auth ----
    def test_health_is_open_the_rest_needs_the_token(self):
        status, health = self.http("/v1/health")
        self.assertEqual((status, health["ok"], health["v"]), (200, True, 1))
        # what `daex doctor` and `daex update` read: the code it runs, and what a restart would cut
        self.assertEqual({"commit", "dirty", "code", "started", "pid", "busy", "approvals", "config"}
                         - health.keys(), set())
        self.assertEqual((health["busy"], health["approvals"]), (0, 0))
        self.assertNotIn("token", json.dumps(health))
        self.assertEqual(self.http("/v1/sessions")[0], 401)
        self.assertEqual(self.http("/v1/sessions", "wrong")[0], 401)
        self.assertEqual(self.http("/v1/sessions", self.token), (200, {"sessions": []}))
        with self.assertRaises(InvalidStatus) as caught:
            Client(self.portal.port, None)
        self.assertEqual(caught.exception.response.status_code, 401)

    def test_token_in_the_query_works_for_clients_without_headers(self):
        ws = connect(f"ws://127.0.0.1:{self.portal.port}/v1/stream?token={self.token}", open_timeout=5)
        ws.send(json.dumps({"v": 1, "type": "hello", "data": {"surface": "text", "caps": {}}}))
        self.assertEqual(json.loads(ws.recv(timeout=15))["type"], "hello")
        ws.close()

    # ---- one session, followed ----
    def test_a_turn_through_the_portal(self):
        self.model.script = [reply(calls=[("read_file", {"path": "notes.txt"})]), reply("It is 42.")]
        c = self.client(root=str(self.root))
        self.assertEqual(c.hello["id"], 0)
        self.assertEqual(c.hello["data"]["root"], str(self.root.resolve()))
        c.send("message.user", text="what is the answer?", ref=1)
        echo = c.until(of("message.user"))
        self.assertEqual((echo["data"]["ref"], echo["data"]["connection"]), (1, c.hello["data"]["connection"]))
        final = c.until(of("message.final"))
        self.assertEqual(final["data"]["text"], "It is 42.")
        logged = [e["id"] for e in c.events if e["id"]]
        self.assertEqual(logged, list(range(1, len(logged) + 1)), "logged ids count from 1")

    def test_two_connections_follow_one_session(self):
        self.model.script = [reply("hello both")]
        tui = self.client(root=str(self.root))
        phone = self.client()  # no root: the latest text session
        self.assertEqual(phone.hello["data"]["session"], tui.hello["data"]["session"])
        phone.send("message.user", text="hi from the phone", ref="p1")
        for c in (tui, phone):
            echo = c.until(of("message.user"))
            self.assertEqual(echo["data"]["connection"], phone.hello["data"]["connection"])
            self.assertEqual(c.until(of("message.final"))["data"]["text"], "hello both")
        self.assertEqual([e["id"] for e in tui.events[1:]], [e["id"] for e in phone.events[1:]])

    def test_a_stop_through_the_portal(self):
        self.model.script = [reply("too late", delay=5)]
        c = self.client(root=str(self.root))
        c.send("message.user", text="slow", ref=1)
        turn = c.until(of("message.user"))["data"]["turn"]
        c.until(of("status", kind="thinking"))
        started = time.time()
        c.send("turn.control", action="stop", turn=turn)
        c.until(of("error", code="stopped"))
        self.assertLess(time.time() - started, 2)

    # ---- the log ----
    def test_catch_up_with_since_and_ids_survive_a_restart(self):
        self.model.script = [reply("one"), reply("two")]
        c = self.client(root=str(self.root))
        c.send("message.user", text="first", ref=1)
        c.until(of("message.final"))
        seen = c.hello["data"]["last"]
        c.close()
        self.portal.stop()
        self.portal = PortalProcess(self.db)  # restart: same log
        again = self.client(root=str(self.root), since=seen)
        replayed = again.until(of("message.final"))
        self.assertEqual(replayed["data"]["text"], "one", "events after `since` are replayed")
        again.send("message.user", text="second", ref=2)
        live = again.until(lambda e: e["type"] == "message.final" and e["data"]["text"] == "two")
        self.assertGreater(live["id"], replayed["id"], "ids keep counting after the restart")
        self.assertEqual(again.hello["data"]["session"], c.hello["data"]["session"])

    def test_listing_sessions(self):
        self.client(root=str(self.root))
        status, body = self.http("/v1/sessions", self.token)
        self.assertEqual(status, 200)
        (s,) = body["sessions"]
        self.assertEqual((s["surface"], s["root"], s["running"], s["followers"]),
                         ("text", str(self.root.resolve()), True, 1))

    def test_the_conversation_from_before_the_portal_is_kept(self):
        legacy = Path(os.environ["XDG_STATE_HOME"]) / "daex/agent-memory.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text(json.dumps({"root": str(self.root.resolve()), "conversation": "c_old",
                                      "messages": [{"role": "user", "content": "earlier"},
                                                   {"role": "assistant", "content": "noted"}],
                                      "notes": []}))
        c = self.client(root=str(self.root))
        self.assertEqual(c.hello["data"]["restored"], 2)
        self.assertFalse(legacy.exists())

    def test_bad_hello_is_refused(self):
        ws = connect(f"ws://127.0.0.1:{self.portal.port}/v1/stream",
                     additional_headers={"Authorization": f"Bearer {self.token}"}, open_timeout=5)
        ws.send(json.dumps({"v": 1, "type": "hello",
                            "data": {"surface": "text", "caps": {}, "root": str(self.root / "missing")}}))
        error = json.loads(ws.recv(timeout=5))
        CORE.validate(error)
        self.assertEqual((error["type"], error["data"]["code"]), ("error", "protocol"))
        self.assertIn("is not a folder", error["data"]["message"])
        with self.assertRaises(ConnectionClosed):
            ws.recv(timeout=5)


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = self.tmp.name

    def tearDown(self):
        if self.old is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.old
        self.tmp.cleanup()

    def check(self, address, token="", whois=None):
        from portal.auth import Gate

        async def fake_whois(_):
            return whois or {}
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return asyncio.run(Gate("secret", fake_whois).check(address, headers, {}))

    def test_local_needs_the_token(self):
        from portal.auth import Refused
        self.assertEqual(self.check("127.0.0.1", "secret").who, "local")
        self.assertEqual(self.check("::1", "secret").who, "local")
        with self.assertRaises(Refused):
            self.check("127.0.0.1", "nope")

    def test_tailnet_needs_a_device_record(self):
        from portal.auth import Refused
        from portal.config import Device, save_devices
        with self.assertRaises(Refused) as caught:
            self.check("100.101.102.103", whois={"node": "pixel-8", "login": "me@example.com"})
        self.assertIn("devices add pixel-8", caught.exception.reason)
        save_devices([Device("phone", "pixel-8", may=["read"])])
        caller = self.check("100.101.102.103", whois={"node": "pixel-8", "login": "me@example.com"})
        self.assertEqual((caller.who, caller.may), ("phone", {"read"}))
        save_devices([Device("phone", "pixel-8", login="someone@else.com")])
        with self.assertRaises(Refused):
            self.check("100.101.102.103", whois={"node": "pixel-8", "login": "me@example.com"})

    def test_other_addresses_are_refused_even_with_the_token(self):
        from portal.auth import Refused
        with self.assertRaises(Refused):
            self.check("192.168.1.20", "secret")

    def test_a_remote_device_cannot_choose_the_folder(self):
        from portal.auth import Caller
        from portal.server import Portal
        portal = Portal(log_=None, gate=None)
        with self.assertRaises(ValueError):
            asyncio.run(portal.choose(Caller("phone"), {"surface": "text", "root": "/etc"}))
        with self.assertRaises(ValueError):
            asyncio.run(portal.choose(Caller("phone"), {"surface": "text", "agent": {"budget": 1}}))


if __name__ == "__main__":
    unittest.main()
