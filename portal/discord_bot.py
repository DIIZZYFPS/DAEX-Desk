"""The Discord bot: a client of the Portal that speaks for people on Discord.

    python -m portal discord run

It holds one connection to the Portal for each place in use (places.py names them, the config's
`discord` says what each gets). A question becomes a message.user, the answer a reply; in the owner's
places approval requests become buttons. What a place may do is the Portal's to enforce: the bot
checks the rules too, but only to know whom to answer. Slash commands are in discord_commands.py.

Its state (which session each place follows, and what is still to be answered) is in
~/.local/state/daex/discord/bot.json, so that answers which came while it was away are still sent.
"""

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import time
import urllib.request
from datetime import datetime

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

import daexconfig
import events

from . import discord_api as api
from . import places
from .auth import CLIENT_HEADER, DISCORD
from .config import DEFAULT_PORT, local_token, state_dir
from .discord_api import DiscordError, Fatal, split

log = logging.getLogger("discord")
IDLE = 600.0  # seconds after which a server's channel is let go, so that its agent can rest
LOOK_EVERY = 5.0  # how often the config is looked at
PORTAL_WITHIN = 45.0  # seconds to wait for a Portal that is starting
TYPING_EVERY = 8.0  # Discord shows it for ten
EDIT_EVERY = 1.5  # of the line that says what he is doing: Discord allows five in five seconds
NAME_CHARS = 40
QUOTE_CHARS = 500
DETAIL_CHARS = 1_400  # of an approval's detail, on its card
THREADS = {10, 11, 12}
NO_PINGS = {"parse": []}  # nothing he writes may ping anybody
DIRECT = {"proxy": None} if "proxy" in inspect.signature(connect.__init__).parameters else {}  # this machine, whatever proxy is set
GIVE_UP = 78  # the exit code that its service does not start again after


def portal_port() -> int:
    return int(os.environ.get("DAEX_PORTAL_PORT") or daexconfig.load()["portal"].get("port") or DEFAULT_PORT)


def portal_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {local_token()}", CLIENT_HEADER: DISCORD}


def portal_get(path: str) -> dict:
    """One of the Portal's HTTP answers. Blocks. Raises OSError or ValueError."""
    request = urllib.request.Request(f"http://127.0.0.1:{portal_port()}{path}", headers=portal_headers())
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def plain(text: str, limit: int) -> str:
    """Somebody else's words on one line, unable to look like ours."""
    text = " ".join(re.sub(r"[\[\]`]", "", str(text)).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def fenced(text: str, language: str = "") -> str:
    return f"```{language}\n" + text.replace("```", "`\u200b``") + "\n```"


class Lost(RuntimeError):
    """The Portal cannot be reached, or will not have this place."""


class Progress:
    """Says that he is at it: typing, and from the first lookup on a line of what he does."""

    def __init__(self, bot: "Bot", channel: str):
        self.bot, self.channel = bot, channel
        self.text = ""
        self.over = asyncio.Event()
        self.task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self.over.set()
        await self.task

    async def _run(self) -> None:
        message, shown, typed = None, "", 0.0
        try:
            while not self.over.is_set():
                if time.monotonic() - typed > TYPING_EVERY:
                    typed = time.monotonic()
                    await self.bot.rest("POST", f"/channels/{self.channel}/typing")
                if self.text != shown:
                    shown = self.text
                    body = {"content": f"-# {shown[:300]}…", "allowed_mentions": NO_PINGS, "flags": 1 << 12}  # makes no sound
                    if message:
                        await self.bot.rest("PATCH", f"/channels/{self.channel}/messages/{message}", {"content": body["content"]})
                    else:
                        message = (await self.bot.rest("POST", f"/channels/{self.channel}/messages", body))["id"]
                try:
                    await asyncio.wait_for(self.over.wait(), EDIT_EVERY)
                except asyncio.TimeoutError:
                    pass
        except DiscordError as exc:
            log.info("showing progress failed: %s", exc)
        if message:
            try:
                await self.bot.rest("DELETE", f"/channels/{self.channel}/messages/{message}")
            except DiscordError as exc:
                log.info("a progress line stays: %s", exc)


class Chat:
    """One place's conversation: its connection to the Portal, and what is under way on it."""

    def __init__(self, bot: "Bot", place: str, channel: str, title: str):
        self.bot, self.place, self.channel, self.title = bot, place, channel, title
        saved = bot.state["chats"].get(place) or {}
        self.session: str = saved.get("session", "")
        self.last: int | None = saved.get("last")
        # turns to be answered here: where, the message that asked ("" for a report), and who
        self.turns: dict[int, list[str]] = {int(t): a for t, a in (saved.get("turns") or {}).items()}
        self.cards: dict[str, list[str]] = saved.get("cards") or {}  # approvals shown: channel, message, its text
        self.progress: dict[int, Progress] = {}
        self.hello: dict = {}
        self.busy: set[int] = set()  # every turn under way, whoever asked
        self.used = time.monotonic()
        self.lock = asyncio.Lock()  # connecting
        self.order = asyncio.Lock()  # questions are sent in the order they were written
        self.waiters: list[tuple] = []
        self.ws = None
        self.task: asyncio.Task | None = None
        self.settle: tuple[int, set[int]] | None = None
        self.access: places.Access | None = None  # what the place got when it connected

    @property
    def full(self) -> bool:
        return self.bot.rules(self.place).level == "full"

    def keep(self) -> None:
        self.bot.state["chats"][self.place] = {"session": self.session, "last": self.last, "channel": self.channel, "title": self.title,
                                               "turns": self.turns, "cards": self.cards}
        self.bot.save()

    # ---- the connection ----
    async def ready(self) -> None:
        """Connected, or raises Lost."""
        async with self.lock:
            if self.ws is not None and self.access == self.bot.rules(self.place):
                return
            await self.leave()
            until = time.monotonic() + PORTAL_WITHIN
            while True:
                try:
                    return await self._connect()
                except (OSError, InvalidStatus, ConnectionClosed, asyncio.TimeoutError) as exc:
                    if time.monotonic() > until:
                        raise Lost("DAEX is not running on its machine.") from exc
                    await asyncio.sleep(2)

    async def _connect(self, again: bool = False) -> None:
        self.access = self.bot.rules(self.place)
        full = self.access.level == "full"
        hello = {"surface": DISCORD, "place": self.place, "title": self.title,
                 "caps": {"markdown": True, "streaming": "none", "approvals": full, "max_message_chars": api.MESSAGE_CHARS}}
        if full:
            hello.update({"session": self.session} if self.session else {"new": True})
        if self.session and self.last is not None:
            hello["since"] = self.last
        ws = await connect(f"ws://127.0.0.1:{portal_port()}/v1/stream", additional_headers=portal_headers(), max_size=None, **DIRECT)
        await ws.send(json.dumps({"v": events.V, "type": events.HELLO, "data": hello}))
        first = json.loads(await asyncio.wait_for(ws.recv(), 150))  # an agent may take a while to start
        if first["type"] != events.HELLO:
            await ws.close()
            why = str(first["data"].get("message") or "it was refused")
            if "no session" in why and self.session and not again:  # deleted on the machine: a new one
                self._left("")
                return await self._connect(again=True)
            raise Lost(why)
        data = self.hello = first["data"]
        if data["session"] != self.session:
            self._left(data["session"])
        if self.last is None or self.last > data["last"]:  # nothing to catch up on
            self.last = data["last"]
        self.ws, self.busy = ws, set(data.get("turns") or [])
        self.settle = (data["last"], set(self.busy))
        self.keep()
        self.task = asyncio.create_task(self._read(ws))

    def _left(self, session: str) -> None:
        """Another session from here on."""
        self.session, self.last, self.turns, self.cards = session, None, {}, {}

    async def _read(self, ws) -> None:
        try:
            await self._settled()
            async for raw in ws:
                try:
                    await self._event(json.loads(raw))
                except DiscordError as exc:  # it could not be shown; the next may
                    log.warning("%s: %s", self.place, exc)
                except Exception:
                    log.exception("%s: an event could not be handled", self.place)
        except ConnectionClosed:
            pass
        if self.ws is not ws:
            return  # left on purpose
        self.ws = None
        if self.full or self.turns:
            self.bot.later(self._back())

    async def _back(self) -> None:
        """The Portal went away while something is owed here: until it is there again."""
        while self.ws is None and self.bot.rules(self.place).level != "off":
            try:
                return await self.ready()
            except Lost as exc:
                log.info("%s: %s", self.place, exc)
                if not self.full:
                    return
                await asyncio.sleep(15)

    async def leave(self) -> None:
        ws, self.ws = self.ws, None
        for progress in list(self.progress.values()):
            await progress.stop()
        self.progress.clear()
        if ws:
            await ws.close()

    async def follow(self, session: str) -> None:
        """Another of the owner's sessions; "" for a new one. What is under way in this one goes on without us."""
        await self.leave()
        self._left(session)
        self.keep()
        await self.ready()

    async def send(self, kind: str, **data) -> None:
        for again in (True, False):
            await self.ready()
            try:
                return await self.ws.send(json.dumps({"v": events.V, "type": kind, "data": data}))
            except (ConnectionClosed, AttributeError):
                self.ws = None
                if not again:
                    raise Lost("DAEX went away. Try again in a moment.") from None

    async def tell(self, kind: str, data: dict, test, within: float) -> dict | None:
        """Send something and give the event that answers it, which is then not shown otherwise. None: there was none."""
        await self.ready()
        found = asyncio.get_running_loop().create_future()
        self.waiters.append((test, found))
        try:
            await self.send(kind, **data)
            return await asyncio.wait_for(found, within)
        except asyncio.TimeoutError:
            return None
        finally:
            self.waiters = [w for w in self.waiters if w[1] is not found]

    async def ask(self, text: str, channel: str, message: str, user: str) -> None:
        self.used = time.monotonic()
        async with self.order:
            await self.send(events.MESSAGE_USER, text=text, ref=f"discord:{channel}:{message}:{user}")

    # ---- what the Portal sends ----
    async def _event(self, event: dict) -> None:
        number, kind, data = event["id"], event["type"], event["data"]
        if number and event["stream"] == f"session:{self.session}":
            if self.last is not None and number <= self.last:
                if kind != events.APPROVAL_REQUEST:  # one still waiting comes again, whatever we have seen
                    return
            else:
                self.last = number
        for test, found in self.waiters:
            if not found.done() and test(event):
                found.set_result(event)
                if kind != events.APPROVAL_DECISION:
                    self._note(kind, data)
                    return self.keep()
        self._note(kind, data)
        await self._show(event, kind, data)
        self.keep()
        await self._settled()

    def _note(self, kind: str, data: dict) -> None:
        """What has to be known of an event whether or not it is shown."""
        turn = data.get("turn")
        if kind in (events.MESSAGE_USER, events.TEAM_REPORT):
            self.busy.add(turn)
        elif kind in (events.MESSAGE_FINAL, events.ERROR):
            self.busy.discard(turn)
        elif kind == events.SESSION_PROJECT:
            self.hello.update({k: data.get(k) for k in ("project", "root")}, projects=data.get("projects") or self.hello.get("projects", []))
        elif kind == events.SESSION_MODE:
            self.hello["mode"] = data["mode"]
        elif kind == events.STATUS and data.get("context"):
            self.hello["context"] = data["context"]
        elif kind == events.SESSION_RESET:
            self.hello.pop("context", None)

    async def _show(self, event: dict, kind: str, data: dict) -> None:
        turn, full = data.get("turn"), self.full
        if kind == events.MESSAGE_USER:
            ref = str(data.get("ref") or "").split(":")
            if len(ref) == 4 and ref[0] == DISCORD:  # asked elsewhere, it is answered there
                self._begin(turn, ref[1:])
        elif kind == events.TEAM_REPORT and full:
            self._begin(turn, [self.channel, "", ""])
        elif kind == events.STATUS and turn in self.progress and data.get("kind") in ("tool", "memory", "approval"):
            self.progress[turn].text = plain(data.get("text", ""), 300)
        elif kind in (events.MESSAGE_FINAL, events.ERROR) and turn in self.turns:
            channel, message, _ = self.turns.pop(turn)
            await self._end(turn)
            said = str(data.get("text") or "(no answer)") if kind == events.MESSAGE_FINAL else f"⚠️ {self._trouble(data, full)}"
            await self.bot.post(channel, said, message)
        elif kind == events.ERROR and turn is None:
            await self.bot.post(self.channel, f"⚠️ {str(data.get('message'))[:500]}")
        elif not full:
            return
        elif kind == events.APPROVAL_REQUEST:
            await self._card(data)
        elif kind == events.APPROVAL_DECISION:
            await self._decided(data)
        elif kind == events.WORKER_STATUS:
            await self.bot.post(self.channel, f"-# {' · '.join(str(data.get('text') or '').split(chr(10)))}")
        elif kind == events.SESSION_PROJECT and data.get("by") != DISCORD:
            who = "Icarus" if data.get("by") == "agent" else "The desktop" if data.get("by") == "local" else str(data.get("by"))
            await self.bot.post(self.channel, f"-# {who} {'opened ' + data['project'] if data.get('project') else 'put the project away'}.")
        elif kind == events.SESSION_MODE and data.get("by") != DISCORD:
            await self.bot.post(self.channel, f"-# The mode is {data['mode']} now.")

    @staticmethod
    def _trouble(data: dict, full: bool) -> str:
        """Why there is no answer. A server is not told addresses, paths or a provider's words."""
        if data.get("code") == "stopped":
            return "Stopped."
        if full:
            return str(data.get("message") or "something went wrong")[:1_500]
        return "The model cannot be reached right now." if data.get("code") == "model" else "Something went wrong. Try again."

    def _begin(self, turn: int, asked: list[str]) -> None:
        self.turns[turn] = asked
        self.progress[turn] = Progress(self.bot, asked[0])

    async def _end(self, turn: int) -> None:
        progress = self.progress.pop(turn, None)
        if progress:
            await progress.stop()

    async def _settled(self) -> None:
        """Once caught up: what we still wait for and nobody works on was lost with a Portal that stopped."""
        if not self.settle or (self.last or 0) < self.settle[0]:
            return
        going, self.settle = self.settle[1], None
        for turn in [t for t in self.turns if t not in going and t not in self.busy]:
            channel, message, _ = self.turns.pop(turn)
            await self._end(turn)
            await self.bot.post(channel, "⚠️ DAEX was restarted before it could answer this. Ask again.", message)
        for turn in self.turns:
            if turn not in self.progress:
                self.progress[turn] = Progress(self.bot, self.turns[turn][0])
        self.keep()

    # ---- approvals, in the owner's places ----
    async def _card(self, data: dict) -> None:
        if data["id"] in self.cards:
            return
        who = data["worker"]["title"] if data.get("worker") else "Icarus"
        sensitive = data.get("risk") == "sensitive"
        detail = str(data.get("detail") or "")
        cut = f"\n-# {len(detail) - DETAIL_CHARS} more characters are not shown: the TUI shows all of it." if len(detail) > DETAIL_CHARS else ""
        ends = datetime.fromisoformat(data["expires"].replace("Z", "+00:00")).timestamp()
        text = (f"{'⚠️ **Sensitive.** ' if sensitive else ''}**{plain(who, 60)} asks to** {plain(data['summary'], 250)}\n"
                + (fenced(detail[:DETAIL_CHARS], "diff" if detail.startswith("--- ") else "") if detail else "")
                + cut + f"\n-# Ends <t:{int(ends)}:R>.")
        message = await self.bot.rest("POST", f"/channels/{self.channel}/messages",
                                      {"content": text, "allowed_mentions": NO_PINGS, "components": buttons(data)})
        self.cards[data["id"]] = [self.channel, message["id"], f"**{plain(who, 60)}** asked to {plain(data['summary'], 250)}"]

    async def _decided(self, data: dict) -> None:
        card = self.cards.pop(data["id"], None)
        if not card:
            return
        how = {"approved": "✅ Approved", "denied": "❌ Denied", "expired": "⌛ Nobody answered in time, so it was not done",
               "cancelled": "No longer asked"}.get(data["decision"], data["decision"])
        by = "" if data.get("by") in (DISCORD, "core") else " on the desktop" if data.get("by") == "local" else f" on {data.get('by')}"
        more = ", and always from now on" if data.get("always") else ""
        if data.get("granted"):
            more = f", with all {data['granted']['label']}" + (" from the whole team" if data["granted"]["scope"] == "team" else "") + " until the mode is switched"
        await self.bot.rest("PATCH", f"/channels/{card[0]}/messages/{card[1]}",
                            {"content": f"{card[2]}\n{how}{by}{more}.", "components": []})


def buttons(data: dict) -> list[dict]:
    """The answers a request can have, as the TUI offers them."""
    def button(label: str, style: int, answer: str) -> dict:
        return {"type": 2, "style": style, "label": label, "custom_id": f"approve:{answer}:{data['id']}"}

    if data["tool"] == "open_project":  # the Portal takes that answer from its own machine only
        return [{"type": 1, "components": [button("Don't", 4, "deny")]}]
    budget = data["tool"] == "budget"
    first = [button("Go on" if budget else "Do it", 3, "once"), button("No more" if budget else "Don't", 4, "deny")]
    if data.get("risk") != "sensitive" and not budget:
        first.append(button("Always allow this", 2, "always"))
    rows = [{"type": 1, "components": first}]
    if data.get("kinds"):
        label = f"All {data['kinds']['label']}"
        rows.append({"type": 1, "components": [button(label[:79] + ("…" if len(label) > 79 else ""), 2, "agent"),
                                               *([button("The same, from the whole team", 2, "team")] if data.get("worker") else [])]})
    return rows


class Bot:
    def __init__(self, rest: api.Rest | None = None):
        self.rest = rest or api.Rest("")
        self.me = self.app = ""
        self.reads_all = False  # the Message Content intent is on
        self.chats: dict[str, Chat] = {}
        self.channels: dict[str, dict] = {}  # those seen, by id
        self.servers: dict[str, str] = {}
        self.file = state_dir() / "discord" / "bot.json"
        try:
            self.state = json.loads(self.file.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("chats", {})
        self._tasks: set[asyncio.Task] = set()

    # ---- settings and state ----
    @staticmethod
    def config() -> dict:
        return daexconfig.load()

    def rules(self, place: str) -> places.Access:
        return places.access(self.config(), place)

    def owner(self) -> str:
        return str(self.config()["discord"].get("owner") or "")

    def save(self) -> None:
        daexconfig._private(self.file, json.dumps(self.state) + "\n")

    def later(self, work) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("a task failed", exc_info=task.exception())

    # ---- places ----
    async def channel(self, channel: str) -> dict:
        if channel not in self.channels:
            self.channels[channel] = await self.rest("GET", f"/channels/{channel}")
        return self.channels[channel]

    async def place_of(self, server: str | None, channel: str, user: str, known: dict | None = None) -> str:
        if not server:
            return f"discord:dm:{user}"
        at = known or {}
        if at.get("type") is None or (at["type"] in THREADS and not at.get("parent_id")):
            at = await self.channel(channel)
        parent = str(at.get("parent_id") or "")
        return f"discord:server:{server}:" + (f"{parent}:{channel}" if at.get("type") in THREADS and parent else channel)

    def chat(self, place: str, channel: str) -> Chat:
        if place not in self.chats:
            server = (places.parse(place) or {}).get("server")
            name = (self.channels.get(channel) or {}).get("name")
            title = "Discord DM" if not server else f"#{name or channel} · {self.servers.get(server) or 'Discord'}"
            self.chats[place] = Chat(self, place, channel, title)
        return self.chats[place]

    async def post(self, channel: str, text: str, reply_to: str = "") -> None:
        for i, part in enumerate(split(text)):
            body = {"content": part, "allowed_mentions": NO_PINGS}
            if reply_to and not i:
                body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": False}
            await self.rest("POST", f"/channels/{channel}/messages", body)

    # ---- what Discord sends ----
    def on_event(self, name: str, data: dict) -> None:
        if name == "READY":
            log.info("connected to Discord as %s", data["user"].get("username"))
        elif name == "GUILD_CREATE":
            self.servers[data["id"]] = data.get("name") or ""
            for c in [*(data.get("channels") or []), *(data.get("threads") or [])]:
                self.channels[c["id"]] = c
        elif name in ("CHANNEL_UPDATE", "THREAD_UPDATE"):
            self.channels[data["id"]] = data
        elif name == "MESSAGE_CREATE":
            self.later(self.message(data))
        elif name == "INTERACTION_CREATE":
            from . import discord_commands
            self.later(discord_commands.interaction(self, data))

    async def message(self, d: dict) -> None:
        author, server = d["author"], d.get("guild_id")
        if author.get("bot") or d.get("webhook_id") or d.get("type", 0) not in (0, 19):
            return
        discord = self.config()["discord"]
        if server and server not in discord["servers"]:
            return
        replied = d.get("referenced_message") or {}
        called = not server or any(m["id"] == self.me for m in d.get("mentions") or []) or (replied.get("author") or {}).get("id") == self.me
        place = await self.place_of(server, d["channel_id"], author["id"])
        rules = self.rules(place)
        if not called and rules.respond != "all":
            return
        if not places.answers(rules, self.owner(), author["id"], (d.get("member") or {}).get("roles") or ()):
            if not server:
                log.info("a direct message from user %s is not answered (owner %s, direct messages %s)",
                         author["id"], "not set" if not self.owner() else "is another" if self.owner() != author["id"] else "is them", discord["dm"])
            return
        text = self.words(d)
        if not text:
            if called:
                await self.post(d["channel_id"], "Ask me something, in the same message.", d["id"] if server else "")
            return
        if rules.gated and server:
            member = d.get("member") or {}
            name = plain(member.get("nick") or author.get("global_name") or author.get("username") or "somebody", NAME_CHARS)
            text = f"[{name} (id {author['id']})] {text}"
        chat = self.chat(place, d["channel_id"])
        chat.channel = d["channel_id"]
        try:
            await self.rest("POST", f"/channels/{d['channel_id']}/typing")
        except DiscordError:
            pass
        try:
            # in a direct message the answer follows the question anyway
            await chat.ask(text, d["channel_id"], d["id"] if server else "", author["id"])
        except Lost as exc:
            log.warning("%s: %s", place, exc)
            await self.post(d["channel_id"], f"⚠️ {exc if rules.level == 'full' else 'I cannot answer right now.'}", d["id"] if server else "")

    def words(self, d: dict) -> str:
        """What a message says, with names for the people it mentions and what it answers to."""
        names = {m["id"]: plain(m.get("global_name") or m.get("username") or "somebody", NAME_CHARS) for m in d.get("mentions") or []}
        text = re.sub(r"<@!?(\d+)>", lambda m: "" if m[1] == self.me else f"@{names.get(m[1], 'somebody')}", d.get("content") or "").strip()
        replied = d.get("referenced_message") or {}
        quoted = plain(replied.get("content") or "", QUOTE_CHARS)
        if quoted and (replied.get("author") or {}).get("id") != self.me:
            by = replied.get("author") or {}
            text += f"\n\n[This is a reply to what {plain(by.get('global_name') or by.get('username') or 'somebody', NAME_CHARS)} wrote: “{quoted}”]"
        files = [plain(a.get("filename") or "a file", 80) for a in d.get("attachments") or []]
        if files and text:
            text += f"\n\n[Attached, which you cannot open: {', '.join(files)}]"
        return text.strip()

    # ---- running ----
    def wants(self) -> tuple:
        """What the connection to Discord depends on: the token, the intents, and the commands."""
        discord = self.config()["discord"]
        rules = [r for s in discord["servers"].values() for r in (s.get("channels") or {}).values() if isinstance(r, dict)]
        servers = list(discord["servers"].values())
        every = any(x.get("respond") == "all" for x in [*servers, *rules])
        full = any(x.get("access") == "full" for x in [*servers, *rules])
        return daexconfig.resolve(discord["token"]) or "", every, full

    async def run(self, parent: int = 0) -> int:
        """Until it is stopped. The exit code: GIVE_UP when starting again would not help."""
        gateway, now = None, None
        try:
            while True:
                if parent and os.getppid() != parent:  # the Portal that started it is gone
                    return 0
                if (wants := self.wants()) != now:
                    if gateway:
                        gateway.cancel()
                    now = wants
                    if not wants[0]:
                        log.error("there is no Discord token: daex portal discord")
                        return GIVE_UP
                    gateway = asyncio.create_task(self._connected(*wants))
                await asyncio.wait({gateway}, timeout=LOOK_EVERY)
                if gateway.done():
                    gateway.result()
                await self._tidy()
        except Fatal as exc:
            log.error("%s", exc)
            return GIVE_UP
        finally:
            if gateway:
                gateway.cancel()
            for chat in self.chats.values():
                await chat.leave()

    async def _connected(self, token: str, every: bool, full: bool) -> None:
        from . import discord_commands
        self.rest.token = token
        while True:
            try:
                app = await self.rest("GET", "/applications/@me")
                break
            except DiscordError as exc:
                if exc.status == 401:
                    raise Fatal(api.FATAL[4004], 401) from None
                log.warning("%s", exc)  # no network yet
                await asyncio.sleep(10)
        self.app, self.me = app["id"], (app.get("bot") or {}).get("id") or app["id"]
        self.reads_all = reads_all(app)
        if every and not self.reads_all:
            log.warning("a channel is set to be answered without a mention, but %s. Until then only mentions are answered", api.FATAL[4014])
        listed = discord_commands.definitions(full)
        mark = hashlib.sha256(json.dumps([self.app, listed], sort_keys=True).encode()).hexdigest()
        if self.state.get("commands") != mark:
            try:
                await self.rest("PUT", f"/applications/{self.app}/commands", listed)
                self.state["commands"] = mark
                self.save()
            except DiscordError as exc:
                log.warning("the slash commands were not registered: %s", exc)
        for place, saved in list(self.state["chats"].items()):  # what came meanwhile, and what still waits for an answer
            if self.rules(place).level == "full" or (saved.get("turns") and self.rules(place).level == "read"):
                chat = self.chat(place, saved["channel"])
                chat.title = saved.get("title") or chat.title
                if chat.session:
                    self.later(chat._back())
        intents = api.GUILDS | api.GUILD_MESSAGES | api.DIRECT_MESSAGES | (api.MESSAGE_CONTENT if every and self.reads_all else 0)
        await api.Gateway(self.rest, intents, self.on_event).run()

    async def _tidy(self) -> None:
        """Let go of channels nobody has asked in for a while, and of those whose rules changed away."""
        for place, chat in list(self.chats.items()):
            rules = self.rules(place)
            level = rules.level
            if chat.ws and chat.access != rules:  # nothing more of what it followed is shown here
                await chat.leave()
                if level == "full":
                    self.later(chat._back())
            if level == "off" or (level == "read" and not chat.turns and time.monotonic() - chat.used > IDLE):
                del self.chats[place]
                await chat.leave()


def reads_all(app: dict) -> bool:
    """Whether the Message Content intent is on, for a small bot or a verified one."""
    return bool(int(app.get("flags") or 0) & (1 << 18 | 1 << 19))


async def main(parent: int = 0) -> int:
    import signal
    bot = Bot()
    work = asyncio.create_task(bot.run(parent))
    loop = asyncio.get_running_loop()
    for name in ("SIGTERM", "SIGINT"):
        try:
            loop.add_signal_handler(getattr(signal, name), work.cancel)
        except (NotImplementedError, AttributeError):  # Windows: Ctrl-C raises KeyboardInterrupt instead
            pass
    try:
        return await work
    except asyncio.CancelledError:
        return 0
