"""The Discord bot, and what keeps a server's channel away from what is the user's.

    python -m unittest tests.test_discord

A pretend Discord (its gateway and REST calls) on this machine, with the real Portal, agents and bot.
"""

import asyncio
import io
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect
from websockets.sync.server import serve

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO)]

import daexconfig  # noqa: E402
import projects  # noqa: E402
from portal import discord_api, discord_bot, discord_setup, menu, places  # noqa: E402
from test_portal import Client, PortalBase  # noqa: E402
from test_protocol import of, reply  # noqa: E402

ME, OWNER, OTHER = "900", "100", "200"
SERVER, CHANNEL, SECOND, UNLISTED, THREAD, DM = "500", "601", "602", "603", "604", "700"
HERE, THERE, MINE = f"discord:server:{SERVER}:{CHANNEL}", f"discord:server:{SERVER}:{SECOND}", f"discord:dm:{OWNER}"


class FakeDiscord:
    def __init__(self):
        self.calls: list[tuple] = []  # (method, path, body, whether it was signed)
        self.identified: list[dict] = []
        self.sockets: list = []
        self.lock = threading.Condition()
        self.next = 1000
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                found = fake.rest(self.command, self.path, body, self.headers.get("Authorization"))
                data = json.dumps(found).encode()
                self.send_response(200 if found is not None else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = answer

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.api = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.ws = serve(self.gateway, "127.0.0.1", 0)
        threading.Thread(target=self.ws.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self.ws.shutdown()

    def rest(self, method, path, body, auth):
        with self.lock:
            self.calls.append((method, path, body, bool(auth)))
            self.next += 1
            number = str(self.next)
            self.lock.notify_all()
        if path == "/gateway/bot":
            return {"url": f"ws://127.0.0.1:{self.ws.socket.getsockname()[1]}"}
        if path == "/applications/@me":
            return {"id": "901", "name": "Icarus", "bot": {"id": ME, "username": "Icarus"}, "owner": {"id": OWNER, "username": "me"}, "flags": 0}
        if path == f"/channels/{THREAD}":
            return {"id": THREAD, "type": 11, "parent_id": CHANNEL, "guild_id": SERVER, "name": "a thread"}
        if method == "GET" and path.startswith("/channels/"):
            return {"id": path.split("/")[2], "type": 0, "guild_id": SERVER, "name": "general"}
        if path == f"/guilds/{SERVER}":
            return {"id": SERVER, "name": "The Club"}
        return {"id": number}

    def gateway(self, ws):
        ws.send(json.dumps({"op": 10, "d": {"heartbeat_interval": 30_000}}))
        try:
            for raw in ws:
                event = json.loads(raw)
                if event["op"] == 1:
                    ws.send(json.dumps({"op": 11}))
                if event["op"] in (2, 6):
                    with self.lock:
                        self.identified.append(event)
                        self.sockets.append(ws)
                        self.lock.notify_all()
                    if event["op"] == 2:
                        url = f"ws://127.0.0.1:{self.ws.socket.getsockname()[1]}"
                        self.send("READY", {"user": {"id": ME, "username": "Icarus"}, "session_id": "g1", "resume_gateway_url": url})
                        self.send("GUILD_CREATE", {"id": SERVER, "name": "The Club", "channels": [
                            {"id": CHANNEL, "type": 0, "name": "general"}, {"id": SECOND, "type": 0, "name": "other"}]})
        except ConnectionClosed:
            pass

    def send(self, name, data):
        self.next += 1
        self.sockets[-1].send(json.dumps({"op": 0, "t": name, "s": self.next, "d": data}))

    def wait(self, test, timeout=30.0):
        """The first call that passes."""
        with self.lock:
            found = []

            def look():
                found[:] = [c for c in self.calls if test(*c)][:1]
                return bool(found)
            if not self.lock.wait_for(look, timeout):
                raise AssertionError(f"no such call; there were: {[c[:3] for c in self.calls]}")
            return found[0]

    def said(self, text, channel=None, timeout=30.0):
        """The body of a message sent with this in it."""
        return self.wait(lambda m, p, b, a: m == "POST" and p == f"/channels/{channel or p.split('/')[2]}/messages"
                         and text in (b or {}).get("content", ""), timeout)[2]

    def words(self):
        return json.dumps([c[2] for c in self.calls if c[2]])


class DiscordBase(PortalBase):
    def setUp(self):
        super().setUp()
        (self.root / ".env").write_text("KEY=hunter2 the answer\n")
        self.project = projects.add(self.root, "private-plans").name
        daexconfig.set_secret("discord", "bot-token")
        self.configure(token="secret:discord", owner=OWNER, dm="full", servers={
            SERVER: {"name": "The Club", "channels": {CHANNEL: {"name": "general"}, SECOND: {"name": "other"}}}})

    def configure(self, **discord):
        cfg = daexconfig.load()
        cfg["discord"].update(discord)
        self.assertEqual(daexconfig.validate(cfg), [])
        daexconfig.save(cfg)

    def place(self, place, **hello) -> Client:
        """The Portal as the bot reaches it."""
        with mock.patch("test_portal.connect", lambda url, additional_headers, **k: connect(
                url, additional_headers={**additional_headers, "X-Daex-Client": "discord"}, **k)):
            return self.client(surface="discord", place=place, caps={"markdown": True}, **hello)


class BotBase(DiscordBase):
    def setUp(self):
        super().setUp()
        self.discord = FakeDiscord()
        os.environ["DAEX_PORTAL_PORT"] = str(self.portal.port)
        self.start()

    def start(self):
        before = len(self.discord.identified)
        ready = threading.Event()

        async def go():
            self.bot = discord_bot.Bot(discord_api.Rest("", self.discord.api))
            self.loop, self.work = asyncio.get_running_loop(), asyncio.current_task()
            ready.set()
            try:
                self.code = await self.bot.run()
            except asyncio.CancelledError:
                pass
        self.thread = threading.Thread(target=lambda: asyncio.run(go()), daemon=True)
        self.thread.start()
        ready.wait(5)
        with self.discord.lock:
            self.assertTrue(self.discord.lock.wait_for(lambda: len(self.discord.identified) > before, 10))
        time.sleep(0.1)

    def stop(self):
        self.loop.call_soon_threadsafe(self.work.cancel)
        self.thread.join(10)

    def tearDown(self):
        self.stop()
        os.environ.pop("DAEX_PORTAL_PORT", None)
        super().tearDown()
        self.discord.close()

    def write(self, text, user=OWNER, channel=DM, mention=True, **more):
        server = {} if channel == DM else {"guild_id": SERVER, "member": {"nick": None, "roles": more.pop("roles", [])}}
        self.discord.next += 1
        number = str(self.discord.next)
        self.discord.send("MESSAGE_CREATE", {
            "id": number, "type": 0, "channel_id": channel, "author": {"id": user, "username": f"user{user}"},
            "content": (f"<@{ME}> " if mention and server else "") + text,
            "mentions": [{"id": ME, "username": "Icarus"}] if mention and server else [], **server, **more})
        return number

    def use(self, command=None, user=OWNER, channel=DM, press=None, permissions="0", values=None, **options):
        """Use a command, or press a button. What was answered to it."""
        self.discord.next += 1
        number = str(self.discord.next)
        who = {"id": user, "username": f"user{user}"}
        data = {"custom_id": press, "values": values} if press else {
            "name": command, "options": [{"name": k, "type": 3, "value": v} for k, v in options.items()]}
        self.discord.send("INTERACTION_CREATE", {
            "id": number, "token": f"tok{number}", "type": 3 if press else 2, "channel_id": channel, "data": data,
            "message": {"id": "1", "content": "x"}, "channel": {"id": channel, "type": 1 if channel == DM else 0},
            **({"user": who} if channel == DM else {"guild_id": SERVER, "member": {"user": who, "roles": [], "permissions": permissions}})})
        first = self.discord.wait(lambda m, p, b, a: p == f"/interactions/{number}/tok{number}/callback")[2]
        if first["type"] in (4, 6):
            return first.get("data", {}).get("content")
        return self.discord.wait(lambda m, p, b, a: m == "PATCH" and p == f"/webhooks/901/tok{number}/messages/@original")[2]


class RulesTest(unittest.TestCase):
    CFG = daexconfig.complete({"discord": {"owner": OWNER, "dm": "full", "servers": {
        SERVER: {"project": "x", "channels": {CHANNEL: {}, SECOND: {"access": "full", "roles": ["9"]}, UNLISTED: {"access": "off"}}},
        "501": {"web": False, "channels": {"*": {}, "5": {"access": "off"}}}}}})

    def at(self, place):
        return places.access(self.CFG, place)

    def test_what_is_not_named_gets_nothing(self):
        for place in ("", "x", "discord:dm:", f"discord:dm:{OTHER}", "discord:server:1:2", f"discord:server:{SERVER}:999",
                      f"discord:server:{SERVER}:{UNLISTED}", "discord:server:501:5", f"{HERE}:x", f"{HERE}\n", "discord:server:../x:1"):
            self.assertEqual(self.at(place).level, "off", place)
        self.assertEqual(places.access(daexconfig.complete({"discord": {"dm": "full"}}), "discord:dm:").level, "off")
        self.assertEqual([self.at(p).level for p in (MINE, HERE, f"{HERE}:{THREAD}", THERE, "discord:server:501:9")],
                         ["full", "read", "read", "full", "read"])
        self.assertEqual((self.at(HERE).project, self.at("discord:server:501:9").web), ("x", False), "a server's rules hold for its channels")

    def test_who_is_answered(self):
        def yes(place, user, *roles):
            return places.answers(self.at(place), OWNER, user, roles)
        self.assertTrue(yes(HERE, OTHER))
        self.assertTrue(yes(THERE, OWNER))
        self.assertFalse(yes(THERE, OTHER, "9"), "full access is the owner's alone, whatever the roles")
        some = places.Access("read", users=("7",), roles=("9",))
        self.assertEqual([places.answers(some, OWNER, u, r) for u, r in (("7", []), ("8", ["9"]), ("8", ["1"]), (OWNER, []))], [True, True, False, True])

    def test_a_place_that_lost_its_rules_is_closed_further(self):
        rules = places.gate(self.CFG, THERE)
        self.assertEqual((rules.level, rules.project, rules.web), ("read", "", False))

    def test_ids_must_be_text(self):
        for discord, word in (({"owner": 123}, "in quotes"), ({"servers": {SERVER: {"channels": {"general": {}}}}}, "is an id"),
                              ({"servers": {SERVER: {"channels": {CHANNEL: {"access": "write"}}}}}, "access must be"), ({"dm": "yes"}, "discord.dm")):
            self.assertIn(word, " ".join(daexconfig.validate(daexconfig.complete({"discord": discord}))))
        shown = daexconfig.shown(daexconfig.complete({"discord": {"token": "in-the-clear"}}))
        self.assertNotIn("in-the", json.dumps(shown))

    def test_long_replies_are_cut_with_their_code_blocks_whole(self):
        text = "x\n```py\n" + "\n".join(f"line {i}" for i in range(900)) + "\n```\n" + "word " * 900
        parts = discord_api.split(text)
        self.assertTrue(all(len(p) <= 2000 and p.count("```") % 2 == 0 for p in parts))
        self.assertEqual(sum(p.count("line ") for p in parts), 900)
        self.assertEqual(discord_api.split("  "), [])


class GatedTest(DiscordBase):
    """What the Portal itself holds to, whatever the bot asks for."""

    def test_a_server_knows_nothing_of_the_user_nor_the_user_of_it(self):
        self.model.script = [reply(calls=[("save_note", {"note": "the user's cat is called Zebra", "everywhere": True})]), reply("noted"),
                             reply(calls=[("recall", {"query": "cat Zebra"})]), reply("I do not know"),
                             reply(calls=[("save_note", {"note": "the club meets on Giraffeday", "everywhere": True})]), reply("noted there"),
                             reply("channel two"), reply("home again")]
        mine = self.client(root=str(self.root))
        mine.send("message.user", text="my cat is Zebra", ref=1)
        mine.until(of("message.final"))
        server = self.place(HERE, title="#general")
        server.send("message.user", text="what is the cat called?", ref=1)
        server.until(of("message.final"))
        asked = json.dumps(self.model.requests[2:4])
        self.assertNotIn("Zebra\"", asked.replace("cat Zebra", ""))
        self.assertNotIn("cat is called", asked)
        self.assertNotIn(str(self.root), asked)
        self.assertNotIn(self.project, json.dumps(self.model.requests[2]["messages"]))
        self.assertEqual({t["function"]["name"] for t in self.model.requests[2]["tools"]}, {"web_search", "web_read", "save_note", "recall"})
        self.assertTrue(all(e["scope"]["visibility"] == "public" for e in server.events if e["id"]))
        server.send("message.user", text="we meet on Giraffeday", ref=2)
        server.until(lambda e: e["type"] == "message.final" and e["data"]["text"] == "noted there")
        second = self.place(THERE)  # the server's channels share what is noted for everywhere
        second.send("message.user", text="when do we meet?", ref=1)
        second.until(of("message.final"))
        self.assertIn("Giraffeday", json.dumps(self.model.requests[-1]["messages"]))
        fresh = self.client(new=True)
        fresh.send("message.user", text="when does the club meet?", ref=1)
        fresh.until(of("message.final"))
        self.assertNotIn("Giraffeday", json.dumps(self.model.requests[-1]["messages"]))
        self.assertIn("Zebra", json.dumps(self.model.requests[-1]["messages"]))
        self.assertTrue((Path(os.environ["XDG_STATE_HOME"]) / f"daex/discord/server-{SERVER}.db").exists())

    def test_it_cannot_reach_another_session_or_be_opened_up(self):
        mine = self.client(root=str(self.root))
        server = self.place(HERE, session=mine.hello["data"]["session"], root=str(self.root), new=True)
        self.assertNotEqual(server.hello["data"]["session"], mine.hello["data"]["session"])
        self.assertEqual((server.hello["data"]["root"], server.hello["data"]["projects"], server.hello["data"]["hands"], server.hello["data"]["mode"]),
                         (None, [], ["read"], "read"))
        here = self.client(session=server.hello["data"]["session"])  # not from this machine either
        for client in (server, here):
            for kind, data in (("project.open", {"project": self.project}), ("mode.set", {"mode": "auto"}), ("team.open", {}),
                               ("worker.start", {"agent": "daex", "task": "x", "project": self.project}), ("budget.set", {}),
                               ("team.say", {"to": "icarus", "text": "x"}), ("worker.land", {})):
                client.send(kind, **data)
                self.assertIn("only be asked", client.until(of("error"))["data"]["message"], kind)
        for kind, data in (("session.delete", {"session": mine.hello["data"]["session"]}), ("approval.decision", {"id": "a", "decision": "approve"}),
                           ("session.rename", {"session": mine.hello["data"]["session"], "title": "x"}),
                           ("device.set", {"name": "x", "remove": True}), ("device.decision", {"node": "x", "decision": "allow"})):
            server.send(kind, **data)
            self.assertEqual(server.until(of("error"))["data"]["code"], "protocol", kind)
        # a later text client is not handed the server's session
        self.assertEqual(self.client().hello["data"]["session"], mine.hello["data"]["session"])
        self.assertEqual(self.place(HERE).hello["data"]["session"], server.hello["data"]["session"], "it comes back to its own")

    def test_places_are_refused_unless_allowed(self):
        for hello in ({"place": f"discord:server:{SERVER}:{UNLISTED}"}, {"place": f"discord:dm:{OTHER}"}, {"place": "nonsense"}, {}):
            with self.assertRaises((AssertionError, ConnectionClosed)):
                self.place(hello.get("place"), **({} if hello else {"new": True}))
        with self.assertRaises((AssertionError, ConnectionClosed)):
            self.client(place=HERE)  # and only the bot names places

    def test_its_project_is_read_without_the_keys_in_it(self):
        self.configure(servers={SERVER: {"channels": {CHANNEL: {"project": self.project, "web": False}}}})
        self.model.script = [reply(calls=[("read_file", {"path": "notes.txt"}), ("read_file", {"path": ".env"}), ("search", {"pattern": "answer"})]), reply("42")]
        server = self.place(HERE)
        self.assertEqual(server.hello["data"]["project"], self.project)
        server.send("message.user", text="the answer?", ref=1)
        server.until(of("message.final"))
        self.assertEqual({t["function"]["name"] for t in self.model.requests[0]["tools"]},
                         {"read_file", "list_dir", "find_files", "search", "save_note", "recall"})
        seen = json.dumps(self.model.requests[1]["messages"])
        self.assertIn("the answer is 42", seen)
        self.assertNotIn("hunter2", seen)

    def test_new_rules_hold_at_once(self):
        mine = self.place(MINE, new=True)
        self.assertEqual(len(mine.hello["data"]["projects"]) > 0, True)
        server = self.place(HERE)
        self.configure(dm="off", servers={SERVER: {"channels": {}}})
        for client in (mine, server):
            client.send("message.user", text="still there?", ref=1)
            with self.assertRaises(ConnectionClosed):
                client.until(of("message.final"), timeout=10)
        self.assertEqual(self.model.requests, [])

    def test_deleting_its_session_erases_what_was_said(self):
        self.model.script = [reply("a secret handshake")]
        server = self.place(HERE)
        server.send("message.user", text="about handshakes", ref=1)
        server.until(of("message.final"))
        self.client().send("session.delete", session=server.hello["data"]["session"])
        store = Path(os.environ["XDG_STATE_HOME"]) / f"daex/discord/server-{SERVER}.db"
        for _ in range(100):
            with sqlite3.connect(store) as db:
                left = db.execute("SELECT count(*) FROM entries").fetchone()[0]
            if not left:
                break
            time.sleep(0.1)
        self.assertEqual(left, 0)


class BotTest(BotBase):
    def test_a_server_is_answered_when_he_is_called(self):
        self.model.script = [reply("hello @everyone"), reply("in the thread")]
        self.write("not for him", user=OTHER, channel=CHANNEL, mention=False)
        self.write("not here", user=OTHER, channel=UNLISTED)
        asked = self.write("hi there", user=OTHER, channel=CHANNEL)
        sent = self.discord.said("hello", CHANNEL)
        self.assertEqual((sent["message_reference"]["message_id"], sent["allowed_mentions"]), (asked, {"parse": []}))
        self.assertEqual(len(self.model.requests), 1)
        self.assertIn(f"[user{OTHER} (id {OTHER})] hi there", json.dumps(self.model.requests[0]["messages"]))
        self.write("and here?", user=OTHER, channel=THREAD)
        self.discord.said("in the thread", THREAD)
        self.assertNotIn("hi there", json.dumps(self.model.requests[1]["messages"]), "a thread is a conversation of its own")

    def test_strangers_get_nothing_in_private_and_no_commands(self):
        self.write("hello", user=OTHER)
        self.assertIn("Nobody is answered", self.use("status", user=OTHER))
        self.assertIn("may not", self.use("mode", user=OTHER, channel=CHANNEL, mode="auto"))
        self.assertIn("full access", self.use("resume", channel=CHANNEL))
        self.assertIn("may not", self.use(press="approve:once:a_1", user=OTHER, channel=CHANNEL))
        self.assertIn("Only a moderator", self.use("new", user=OTHER, channel=CHANNEL)["content"])
        self.assertIn("fresh", self.use("new", user=OTHER, channel=CHANNEL, permissions=str(1 << 13))["content"])
        self.assertEqual(self.model.requests, [])
        registered = self.discord.wait(lambda m, p, b, a: m == "PUT")[2]
        self.assertEqual({c["name"] for c in registered if 0 in c["contexts"]}, {"new", "stop", "status", "help"})

    def test_the_owners_messages_have_all_of_it(self):
        self.model.script = [reply("a first answer"), reply("a second")]
        self.write("remember the first")
        self.discord.said("a first answer", DM)
        status = self.use("status")["content"]
        self.assertIn("remember the first", status)
        self.assertIn("Project: none", status)
        menu = self.use("project")
        self.assertIn(self.project, json.dumps(menu["components"]))
        self.assertIn("is open", self.use(press="pick:project:project", values=[self.project])["content"])
        self.assertIn("**auto**", self.use("mode", mode="auto")["content"])
        self.assertIn("“Work” now", self.use("rename", name="Work")["content"])
        self.assertIn("A new session", self.use("new")["content"])
        self.write("something else")
        self.discord.said("a second", DM)
        self.assertNotIn("remember the first", json.dumps(self.model.requests[-1]["messages"]))
        back = self.use("resume")["components"][0]["components"][0]
        (option,) = [o for o in back["options"] if o["label"] == "Work"]
        self.assertIn("Work", self.use(press=back["custom_id"], values=[option["value"]])["content"])
        self.assertIn(self.project, self.use("status")["content"])
        for name in ("help", "usage", "devices", "budget", "team", "agent", "lead", "land", "back", "stop"):
            self.assertNotIn("failed", self.use(name)["content"], name)

    def test_approvals_are_buttons_for_the_owner(self):
        cfg = daexconfig.load()
        cfg["agent"].update(hands=["read", "write"], orchestrate=False)
        daexconfig.save(cfg)
        self.assertIn("is open", self.use("project", project=self.project)["content"])
        self.model.script = [reply(calls=[("write_file", {"path": "new.txt", "content": "made ```here\n"})]), reply("written")]
        self.write("make a file")
        card = self.discord.said("asks to", DM)
        (yes, no, always) = card["components"][0]["components"]
        self.assertFalse((self.root / "new.txt").exists())
        self.assertIsNone(self.use(press=yes["custom_id"]))
        self.discord.said("written", DM)
        self.assertEqual((self.root / "new.txt").read_text(), "made ```here\n")
        closed = self.discord.wait(lambda m, p, b, a: m == "PATCH" and "Approved" in (b or {}).get("content", ""))[2]
        self.assertEqual(closed["components"], [])
        self.use(press=no["custom_id"])
        self.discord.wait(lambda m, p, b, a: m == "PATCH" and "not waiting" in (b or {}).get("content", ""))

    def test_an_answer_that_came_while_it_was_away_is_still_sent(self):
        self.model.script = [reply("worth the wait", delay=3)]
        asked = self.write("slow one", user=OTHER, channel=CHANNEL)
        for _ in range(100):
            if self.model.requests:
                break
            time.sleep(0.05)
        time.sleep(0.3)
        self.stop()
        time.sleep(3.5)
        self.assertNotIn("worth the wait", self.discord.words())
        self.start()
        self.assertEqual(self.discord.said("worth the wait", CHANNEL)["message_reference"]["message_id"], asked)
        time.sleep(0.5)
        self.assertEqual(self.discord.words().count("worth the wait"), 1)

    def test_a_channel_that_loses_full_access_starts_from_nothing(self):
        self.model.script = [reply("between us"), reply("to everyone")]
        self.configure(servers={SERVER: {"channels": {CHANNEL: {"access": "full"}}}})
        self.write("not for you", user=OTHER, channel=CHANNEL)
        self.write("my private matter", channel=CHANNEL)
        self.discord.said("between us", CHANNEL)
        self.assertEqual(len(self.model.requests), 1)
        self.configure(servers={SERVER: {"channels": {CHANNEL: {"access": "read"}}}})
        self.write("what did they say?", user=OTHER, channel=CHANNEL)
        self.discord.said("to everyone", CHANNEL)
        self.assertNotIn("private matter", json.dumps(self.model.requests[1]["messages"]))
        self.assertIn("Read only", self.use("status", user=OTHER, channel=CHANNEL)["content"])

    def test_it_goes_on_after_the_gateway_or_the_portal_went_away(self):
        self.model.script = [reply("one"), reply("two"), reply("three")]
        self.write("first")
        self.discord.said("one", DM)
        with self.discord.lock:
            self.discord.sockets[-1].close(4000)
            self.assertTrue(self.discord.lock.wait_for(lambda: len(self.discord.identified) > 1, 15))
        self.assertEqual((self.discord.identified[-1]["op"], self.discord.identified[-1]["d"]["session_id"]), (6, "g1"))
        self.write("second")
        self.discord.said("two", DM)
        self.portal.stop()
        self.portal = type(self.portal)(self.db)
        os.environ["DAEX_PORTAL_PORT"] = str(self.portal.port)
        self.write("third")
        self.discord.said("three", DM)
        self.assertIn("second", json.dumps(self.model.requests[-1]["messages"]), "the same conversation")

    def test_a_server_is_not_told_what_went_wrong_inside(self):
        self.model.close()
        self.write("anyone?", user=OTHER, channel=CHANNEL)
        self.discord.said("cannot be reached right now", CHANNEL)
        self.assertNotIn("127.0.0.1", self.discord.words())
        self.model = type(self.model)()


class SetupTest(DiscordBase):
    def setUp(self):
        super().setUp()
        self.discord = FakeDiscord()
        self.ran: list[tuple] = []

        def systemctl(*args):
            self.ran.append(args)
            return mock.Mock(returncode=0, stdout="LoadState=loaded\nactive\n", stderr="")
        self.patches = [mock.patch.object(discord_setup, "_systemctl", systemctl),
                        mock.patch.object(discord_setup, "Rest", lambda token: discord_api.Rest(token, self.discord.api))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.discord.close()
        super().tearDown()

    def daex(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            return discord_setup.main(list(argv)), out.getvalue()

    def test_channels_are_allowed_and_denied(self):
        link = f"https://discord.com/channels/{SERVER}/{UNLISTED}"
        code, out = self.daex("allow", link, "--project", self.project, "--web", "no", "--user", "7")
        self.assertEqual(code, 0, out)
        self.assertEqual(places.access(daexconfig.load(), f"discord:server:{SERVER}:{UNLISTED}"),
                         places.Access("read", project=self.project, web=False, users=("7",)))
        self.assertEqual(self.daex("allow", link, "--access", "full", "--yes")[0], 0)
        self.assertEqual(self.daex("allow", link, "--project", "nothing")[0], 1)
        self.assertIn("full, for you alone", self.daex("status")[1])
        self.assertEqual(self.daex("deny", UNLISTED)[0], 0)
        self.assertEqual(places.access(daexconfig.load(), f"discord:server:{SERVER}:{UNLISTED}").level, "off")
        self.assertEqual(self.daex("owner", "me")[0], 1)

    def guilds(self):
        old = self.discord.rest

        def rest(method, path, body, auth):
            if path == "/users/@me/guilds":
                return [{"id": SERVER, "name": "The Club"}, {"id": "501", "name": "Another\x1b[2J"}]
            if path == f"/guilds/{SERVER}/channels":
                return [{"id": "9", "type": 4, "name": "Rooms", "position": 0}, {"id": UNLISTED, "type": 0, "name": "late", "position": 0, "parent_id": "9"},
                        {"id": SECOND, "type": 0, "name": "other", "position": 2}, {"id": CHANNEL, "type": 0, "name": "general", "position": 1}]
            if path == "/guilds/501/channels":
                return [{"id": "777", "type": 5, "name": "news", "position": 0}]
            return old(method, path, body, auth)
        self.discord.rest = rest

    def test_channels_are_ticked_on_a_list(self):
        self.guilds()
        self.configure(servers={SERVER: {"channels": {CHANNEL: {"project": self.project}, SECOND: {}, "12345": {}}}})
        seen = []

        def many(title, rows, ticked):
            seen.extend((r.group, r.label, r.note, r.what in ticked) for r in rows)
            return {r.what for r in rows if r.label in ("#general", "#late", "#news")}
        with mock.patch.object(menu, "many", many):
            code, out = self.daex("channels")
        self.assertEqual(code, 0, out)
        self.assertEqual([x[1:] for x in seen], [("#news", "announcements", False), ("#general", "", True), ("#other", "", True), ("#late", "Rooms", False)])
        self.assertNotIn("\x1b", out)
        servers = daexconfig.load()["discord"]["servers"]
        self.assertEqual(set(servers[SERVER]["channels"]), {CHANNEL, UNLISTED, "12345"}, "one it cannot see is left alone")
        self.assertEqual(servers[SERVER]["channels"][CHANNEL]["project"], self.project, "what stays ticked keeps its rules")
        self.assertEqual(servers["501"]["channels"]["777"]["access"], "read")

    def test_unticking_holds_where_every_channel_is_answered(self):
        self.guilds()
        self.configure(servers={SERVER: {"channels": {"*": {}}}})
        before = daexconfig.load()["discord"]
        with mock.patch.object(menu, "many", lambda *a: None):
            self.assertEqual(self.daex("channels")[0], 0)
        self.assertEqual(daexconfig.load()["discord"], before, "Escape changes nothing")
        with mock.patch.object(menu, "many", lambda title, rows, ticked: ticked - {r.what for r in rows if r.label == "#other"}):
            self.assertEqual(self.daex("channels")[0], 0)
        self.assertEqual([places.access(daexconfig.load(), p).level for p in (HERE, THERE)], ["read", "off"])

    def test_a_home_folder_is_never_given_to_a_server(self):
        with mock.patch.object(Path, "home", lambda: self.root):
            self.assertEqual(places.root(places.Access("read", project=self.project)), "")
            self.assertEqual(self.daex("allow", CHANNEL, "--project", self.project)[0], 1)

    def test_without_systemd_the_portal_runs_it(self):
        from portal import server
        started = []

        async def spawn(*args, **kw):
            started.append(args)
            return mock.Mock(returncode=None, wait=lambda: asyncio.sleep(60), terminate=lambda: started.append("ended"))

        async def go():
            with mock.patch.object(asyncio, "create_subprocess_exec", spawn):
                task = asyncio.create_task(server.keep_bot())
                await asyncio.sleep(0.2)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        asyncio.run(go())
        self.assertEqual(started[0][1:5], ("-m", "portal", "discord", "run"))
        self.assertEqual(started[1:], ["ended"])

    def test_its_service_follows_the_portals(self):
        with redirect_stdout(io.StringIO()):
            self.assertTrue(discord_setup.install())
        unit = discord_setup.unit_path().read_text()
        for line in ("PartOf=daex-portal.service", "WantedBy=daex-portal.service", "-m portal discord run"):
            self.assertIn(line, unit)
        self.assertIn(("enable", "daex-discord.service"), self.ran)
        self.assertFalse(discord_setup.refresh_unit())
        self.assertEqual(self.daex("remove")[0], 0)
        self.assertFalse(discord_setup.unit_path().exists())
        self.assertEqual((daexconfig.secrets(), daexconfig.load()["discord"]["token"]), ({}, ""))


class MenuTest(unittest.TestCase):
    ROWS = [menu.Row("#general", value=1, group="A"), menu.Row("#other", value=2, group="A"), menu.Row("#general", value=3, group="B")]

    def press(self, text, ticked=None):
        shown = menu.Menu("Where?", self.ROWS, ticked)
        done = [shown.press(k) for k in menu.split(text)]
        return shown, done[-1]

    def test_keys(self):
        self.assertEqual(list(menu.split("\x1b[A\x1bOBa \r\x1b[1;5C\x1b")), ["up", "down", "a", " ", "enter", "escape"])
        shown, done = self.press(" \x1b[B\x1b[B \r", set())
        self.assertEqual((shown.ticked, done), ({1, 3}, True))
        self.assertEqual(self.press("other \r", {1})[0].ticked, {1, 2}, "found by typing, the rest stays ticked")
        self.assertEqual(self.press("\x1b[A")[0].at, 2, "it goes round")

    def test_enter_with_nothing_ticked_is_asked_about_once(self):
        shown, done = self.press("\r", set())
        self.assertFalse(done)
        self.assertIn("Space", shown.lines(40)[-1])
        self.assertTrue(shown.press("enter"))
        self.assertTrue(self.press(" \r", {1})[1], "all unticked on purpose")
        self.assertFalse(self.press("zzz\r")[1], "nothing to pick")

    def test_a_long_list_fits(self):
        shown = menu.Menu("Where?", [menu.Row(f"#c{i}", value=i) for i in range(200)], set())
        for _ in range(150):
            shown.press("down")
        lines = shown.lines(24)
        self.assertLess(len(lines), 24)
        self.assertTrue(any("#c150 " in line for line in lines))

    def test_numbers_where_there_is_no_terminal(self):
        with mock.patch.object(menu, "able", lambda: False), redirect_stdout(io.StringIO()):
            with mock.patch("builtins.input", side_effect=["9", "1, 2"]):
                self.assertEqual(menu.many("Where?", self.ROWS, {1}), {2})
            with mock.patch("builtins.input", side_effect=["", "3"]):
                self.assertEqual(menu.one("Where?", self.ROWS), 3)

    @unittest.skipIf(menu.termios is None, "needs a Unix terminal")
    def test_in_a_terminal(self):
        import pty
        import select
        code = ("from portal import menu\nrows=[menu.Row('#a',value=1),menu.Row('#b',value=2)]\n"
                "print('GOT', menu.many('Where?', rows, {1}), menu.one('One?', rows), menu.one('Esc?', rows))\n")
        pid, fd = pty.fork()
        if not pid:
            os.chdir(REPO)
            os.environ["TERM"] = "xterm"
            os.execv(sys.executable, [sys.executable, "-c", code])
        seen = b""
        try:
            for wait, keys in ((b"Where?", b"\x1b[B \r"), (b"One?", b"\x1b[B\r"), (b"Esc?", b"\x1b"), (b"GOT", b"")):
                until = time.monotonic() + 10
                while wait not in seen or not seen.endswith(b"\n"):
                    self.assertTrue(select.select([fd], [], [], max(0, until - time.monotonic()))[0], seen)
                    seen += os.read(fd, 4096)
                os.write(fd, keys)
        finally:
            os.close(fd)
            os.waitpid(pid, 0)
        self.assertIn(b"GOT {1, 2} 2 None", seen)
        self.assertIn(b"\x1b[?25h", seen, "the cursor is back")


del PortalBase, DiscordBase, BotBase

if __name__ == "__main__":
    unittest.main()
