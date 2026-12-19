"""The part of Discord's API that the bot uses: its gateway (a WebSocket) and REST calls.

Written on what DAEX already needs (websockets, urllib) rather than on a library, as providers.py is.
https://docs.discord.com/developers/events/gateway
"""

import asyncio
import json
import logging
import random
import re
import time
import urllib.error
import urllib.request

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

log = logging.getLogger("discord")
API = "https://discord.com/api/v10"
AGENT = "DiscordBot (self-hosted, 1.0)"  # Discord asks for this form; it says nothing of who runs it
MESSAGE_CHARS = 2_000  # the most a message can hold
RETRIES = 4
# Intents: which events the gateway sends.
GUILDS, GUILD_MESSAGES, DIRECT_MESSAGES, MESSAGE_CONTENT = 1 << 0, 1 << 9, 1 << 12, 1 << 15
FATAL = {4004: "Discord does not accept the bot's token: daex portal discord token sets a new one",
         4013: "Discord does not know one of the intents asked for",
         4014: "the Message Content intent is off: turn it on at https://discord.com/developers/applications (Bot), "
               "or have the bot answer only when mentioned"}
EPHEMERAL = 1 << 6  # a message only the one who used the command sees


class DiscordError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class Fatal(DiscordError):
    """Trying again will not help."""


class Rest:
    def __init__(self, token: str, api: str = API):
        self.token, self.api = token, api

    def call(self, method: str, path: str, body=None, auth: bool = True):
        """One request, waiting out rate limits. Blocks: `__call__` is the one for the event loop."""
        data = json.dumps(body).encode() if body is not None else None
        headers = {"User-Agent": AGENT, "Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = f"Bot {self.token}"
        for attempt in range(RETRIES):
            request = urllib.request.Request(self.api + path, data, headers, method=method)
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    text = response.read()
                    return json.loads(text) if text else None
            except urllib.error.HTTPError as exc:
                with exc:
                    text = exc.read().decode(errors="replace")
                try:
                    said = json.loads(text)
                except ValueError:
                    said = {}
                said = said if isinstance(said, dict) else {}
                if attempt + 1 < RETRIES and (exc.code == 429 or exc.code >= 500):
                    time.sleep(min(60.0, float(said.get("retry_after") or 2 ** attempt)))
                    continue
                # the path can hold an interaction's token: it is not repeated
                raise DiscordError(f"Discord refused ({exc.code}): {said.get('message') or 'no reason given'}", exc.code) from None
            except OSError as exc:
                # Sent or not, nobody knows: only what can be repeated without harm is.
                if attempt + 1 < RETRIES and method != "POST":
                    time.sleep(2 ** attempt)
                    continue
                raise DiscordError(f"Discord cannot be reached: {exc}") from None

    async def __call__(self, method: str, path: str, body=None, auth: bool = True):
        return await asyncio.to_thread(self.call, method, path, body, auth)


class Gateway:
    """Receives events, and stays connected: `on_event(name, data)` is called for each."""

    def __init__(self, rest: Rest, intents: int, on_event):
        self.rest, self.intents, self.on_event = rest, intents, on_event
        self.seq: int | None = None
        self.session = self.resume_url = ""
        self.acked = True

    async def run(self) -> None:
        wait = 1.0
        while True:
            began = time.monotonic()
            try:
                url = self.resume_url or (await self.rest("GET", "/gateway/bot"))["url"]
                await self._connected(f"{url}/?v=10&encoding=json")
            except Fatal:
                raise
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd else 0
                if code in FATAL:
                    raise Fatal(FATAL[code], code) from None
                if code in (4007, 4009):
                    self._forget()
                log.info("the gateway closed (%s); connecting again", code or "no reason")
            except DiscordError as exc:
                if exc.status == 401:
                    raise Fatal(FATAL[4004], 401) from None
                log.warning("%s", exc)
            except (OSError, asyncio.TimeoutError, ValueError) as exc:
                log.warning("no connection to Discord: %s", exc)
                self.resume_url = ""  # that address may be the trouble; the session can still be resumed
            wait = 1.0 if time.monotonic() - began > 60 else min(wait * 2, 60.0)
            await asyncio.sleep(wait * (0.5 + random.random() / 2))

    def _forget(self) -> None:
        self.seq, self.session, self.resume_url = None, "", ""

    async def _connected(self, url: str) -> None:
        # a large server's GUILD_CREATE is over the usual limit for a message
        async with connect(url, max_size=None, open_timeout=20, user_agent_header=AGENT) as ws:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 20))
            self.acked = True
            beating = asyncio.create_task(self._beat(ws, hello["d"]["heartbeat_interval"] / 1000))
            try:
                if self.session:
                    await self._send(ws, 6, {"token": self.rest.token, "session_id": self.session, "seq": self.seq})
                else:
                    await self._send(ws, 2, {"token": self.rest.token, "intents": self.intents,
                                             "properties": {"os": "unknown", "browser": "self-hosted", "device": "self-hosted"}})
                async for raw in ws:
                    if await self._received(ws, json.loads(raw)):
                        return
                raise ws.protocol.close_exc  # a clean close ends the loop quietly
            finally:
                beating.cancel()

    async def _received(self, ws, event: dict) -> bool:
        """True: connect again."""
        op = event["op"]
        if event.get("s") is not None:
            self.seq = event["s"]
        if op == 1:
            await self._send(ws, 1, self.seq)
        elif op == 11:
            self.acked = True
        elif op == 7:
            return True
        elif op == 9:
            if not event.get("d"):
                self._forget()
            await asyncio.sleep(1 + random.random() * 4)
            return True
        elif op == 0:
            if event["t"] == "READY":
                self.session, self.resume_url = event["d"]["session_id"], event["d"]["resume_gateway_url"]
            try:
                self.on_event(event["t"], event["d"])
            except Exception:  # one event's trouble must not end the connection
                log.exception("handling %s failed", event["t"])
        return False

    async def _beat(self, ws, every: float) -> None:
        await asyncio.sleep(every * random.random())
        while True:
            if not self.acked:  # nobody is there any more
                return await ws.close(4000, "no heartbeat")
            self.acked = False
            try:
                await self._send(ws, 1, self.seq)
            except ConnectionClosed:
                return
            await asyncio.sleep(every)

    @staticmethod
    async def _send(ws, op: int, data) -> None:
        await ws.send(json.dumps({"op": op, "d": data}))


def split(text: str, limit: int = MESSAGE_CHARS) -> list[str]:
    """A reply in as many messages as it needs: cut between lines or words, with a code block that is
    cut closed, and opened again in the next."""
    parts, fence = [], ""
    text = text.strip()
    while text:
        opening = f"{fence}\n" if fence else ""
        room = limit - len(opening) - 4  # for closing it
        if len(text) <= room:
            parts.append(opening + text)
            break
        cut = max(text.rfind("\n", room // 2, room), 0) or max(text.rfind(" ", room // 2, room), 0) or room
        piece, text = text[:cut], text[cut:]
        text = text[1:] if text[:1] in "\n " else text
        for mark in re.findall(r"^\s*(```\S*)", piece, re.M):
            fence = "" if fence else mark
        parts.append(opening + piece + ("\n```" if fence else ""))
    return parts
