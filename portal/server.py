"""The Portal's endpoints: /v1/stream (WebSocket), /v1/health and /v1/sessions (HTTP).

A connection starts with the client's hello, which names a session to follow: a session id,
or a folder (`root`) whose session of that surface kind is followed or started, or, with
neither, the latest session of that surface kind. A remote device cannot choose a folder or
the agent's settings: it follows what the desktop set up. The Portal answers with its own
hello (id 0), then the logged events after `since`, then everything live.
"""

import asyncio
import json
import logging
import signal
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

import events

from .auth import Caller, Gate, Refused, tailnet_addresses
from .config import DEFAULT_PORT, Settings, local_token, state_dir
from .log import Log
from .sessions import Connection, Session, new_row

log = logging.getLogger("portal")
HELLO_TIMEOUT = 10.0
# What each client event needs the caller to be allowed.
NEEDS = {events.MESSAGE_USER: "chat", events.SESSION_NEW: "chat", events.TURN_CONTROL: "chat",
         events.APPROVAL_DECISION: "approve"}


def notice(kind: str, data: dict, stream: str = "session:none") -> dict:
    """An event for one connection only: id 0, not logged."""
    return {"v": events.V, "id": 0, "ts": events.now(), "stream": stream,
            "scope": {"conversation": "none", "visibility": "private"},
            "actor": events.SYSTEM, "type": kind, "data": data}


def refusal(code: str, message: str, stream: str = "session:none") -> dict:
    return notice(events.ERROR, {"turn": None, "code": code, "message": message}, stream)


class Portal:
    def __init__(self, log_: Log, gate: Gate, settings=Settings.load):
        self.log = log_
        self.gate = gate
        self.settings = settings  # read each time a session starts, so setup changes apply
        self.sessions: dict[str, Session] = {}
        self._callers: dict[int, Caller] = {}

    # ---- HTTP, and the check before a WebSocket opens ----
    async def process_request(self, connection: ServerConnection, request):
        url = urlsplit(request.path)
        if url.path == "/v1/health":
            return _json(connection, HTTPStatus.OK, {"ok": True, "v": events.V})
        if url.path not in ("/v1/stream", "/v1/sessions"):
            return _json(connection, HTTPStatus.NOT_FOUND, {"error": "not found"})
        try:
            caller = await self.gate.check(connection.remote_address[0], request.headers,
                                           parse_qs(url.query))
        except Refused as exc:
            log.info("refused %s: %s", connection.remote_address[0], exc.reason)
            return _json(connection, HTTPStatus(exc.status), {"error": exc.reason})
        if url.path == "/v1/sessions":
            return _json(connection, HTTPStatus.OK, {"sessions": self.listing()})
        self._callers[id(connection)] = caller
        return None  # go on and open the WebSocket

    def listing(self) -> list[dict]:
        out = []
        for row in self.log.sessions():
            live = self.sessions.get(row.id)
            out.append({"session": row.id, "conversation": row.conversation, "surface": row.surface,
                        "root": row.root, "active": row.active,
                        "running": bool(live and live.running),
                        "followers": len(live.connections) if live else 0,
                        "last": self.log.last(f"session:{row.id}")})
        return out

    # ---- a WebSocket connection ----
    async def handler(self, ws: ServerConnection) -> None:
        caller = self._callers.pop(id(ws), None)
        if caller is None:
            return await ws.close(1008, "not authorised")
        try:
            first = events.parse(await asyncio.wait_for(ws.recv(), HELLO_TIMEOUT))
            if first["type"] != events.HELLO:
                raise events.ProtocolError(f"send hello first, not {first['type']}")
            session = await self.choose(caller, first["data"])
        except (events.ProtocolError, ValueError, LookupError, RuntimeError, asyncio.TimeoutError) as exc:
            code = "fatal" if isinstance(exc, RuntimeError) else "protocol"
            await ws.send(json.dumps(refusal(code, str(exc) or "no hello")))
            return await ws.close(1008 if code == "protocol" else 1011, "no session")
        except ConnectionClosed:
            return

        hello = first["data"]
        surface = str(hello.get("surface", "text"))
        connection = Connection(events.new_id("k"), caller.who, caller.may, surface)
        since = hello.get("since")
        info = session.info
        last = self.log.last(session.stream)
        connection.put(notice(events.HELLO, {
            "session": session.row.id, "conversation": session.row.conversation,
            "surface": session.row.surface, "root": session.row.root,
            "restored": int(info.get("restored", 0)), "endpoint": session.settings.endpoint,
            "budget": int(info.get("budget") or session.settings.budget),
            "max_turns": session.settings.max_turns,
            "hands": list(info.get("hands") or session.settings.hands),
            "connection": connection.id, "last": last}, session.stream))
        session.attach(connection, since if isinstance(since, int) else None)
        log.info("%s follows %s (%s)", caller.who, session.row.id, connection.id)
        writer = asyncio.create_task(self._write(ws, connection))
        try:
            async for raw in ws:
                await self.receive(session, connection, raw)
        except ConnectionClosed:
            pass
        finally:
            session.detach(connection)
            connection.put(None)
            await writer
            log.info("%s left %s", caller.who, session.row.id)

    async def _write(self, ws: ServerConnection, connection: Connection) -> None:
        while (event := await connection.outbox.get()) is not None:
            try:
                await ws.send(json.dumps(event))
            except ConnectionClosed:
                return

    async def receive(self, session: Session, connection: Connection, raw) -> None:
        try:
            event = events.parse(raw if isinstance(raw, str) else raw.decode())
        except (events.ProtocolError, UnicodeDecodeError) as exc:
            return connection.put(refusal("protocol", str(exc), session.stream))
        if event["type"] == events.HELLO:
            return connection.put(refusal("protocol", "this connection has already said hello",
                                          session.stream))
        need = NEEDS.get(event["type"])
        if need and need not in connection.may:
            return connection.put(refusal("protocol", f"{connection.who} may not {need}",
                                          session.stream))
        try:
            await session.send(connection, event)
        except RuntimeError as exc:
            connection.put(refusal("internal", str(exc), session.stream))

    # ---- which session a hello follows ----
    async def choose(self, caller: Caller, hello: dict) -> Session:
        surface = str(hello.get("surface", "text"))
        caps = hello.get("caps") if isinstance(hello.get("caps"), dict) else {}
        local = caller.who == "local"
        settings = self.settings()
        wanted = hello.get("agent") if isinstance(hello.get("agent"), dict) else {}
        if wanted and not local:
            raise ValueError("only this machine can set the agent's settings")
        if wanted:
            settings.endpoint = str(wanted.get("endpoint") or settings.endpoint)
            settings.budget = int(wanted.get("budget") or settings.budget)
            settings.max_turns = int(wanted.get("max_turns") or settings.max_turns)
            if isinstance(wanted.get("hands"), list):
                settings.hands = tuple(h for h in wanted["hands"] if h in ("read", "write", "run"))

        row = None
        if hello.get("session"):
            row = self.log.session(str(hello["session"]))
            if row is None:
                raise LookupError(f"no session {hello['session']}")
        elif hello.get("root"):
            if not local:
                raise ValueError("only this machine can choose the folder")
            root = Path(str(hello["root"])).expanduser().resolve()
            if not root.is_dir():
                raise ValueError(f"{root} is not a folder")
            row = self.log.find(surface, str(root)) or new_row(self.log, surface, str(root))
        else:
            row = self.log.find(surface)
            if row is None:
                if not local:
                    raise LookupError("no session to follow yet: start one on the desktop")
                row = new_row(self.log, surface, str(Path(settings.root).expanduser().resolve()))

        session = self.sessions.get(row.id)
        if session is None:
            session = self.sessions[row.id] = Session(row, settings, caps, self.log)
            await session.start()
        elif wanted and _differs(session.settings, settings):
            await session.restart(settings)
        elif not session.running:
            await session.start()
        return session

    async def close(self) -> None:
        await asyncio.gather(*(s.stop() for s in self.sessions.values()), return_exceptions=True)
        self.log.close()


def _differs(a: Settings, b: Settings) -> bool:
    return ((a.endpoint, a.budget, a.max_turns, a.hands) != (b.endpoint, b.budget, b.max_turns, b.hands))


def _json(connection: ServerConnection, status: HTTPStatus, body: dict):
    response = connection.respond(status, json.dumps(body) + "\n")
    response.headers["Content-Type"] = "application/json"
    return response


async def run(port: int = DEFAULT_PORT, local_only: bool = False, db: Path | None = None,
              ready=None, handle_signals: bool = True) -> None:
    """Serve until SIGTERM or SIGINT. Listens on localhost and the Tailscale addresses only.

    `ready(port, stop)` is called once listening; calling `stop()` from any thread ends it.
    """
    loop = asyncio.get_running_loop()
    hosts = ["127.0.0.1"] + ([] if local_only else await tailnet_addresses())
    log_ = Log(db or state_dir() / "portal.db")
    log_.close_open_approvals()
    portal = Portal(log_, Gate(local_token()))
    done = loop.create_future()

    def stop() -> None:
        loop.call_soon_threadsafe(lambda: done.done() or done.set_result(None))

    if handle_signals:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop)
    async with serve(portal.handler, hosts, port, process_request=portal.process_request,
                     max_size=2**20, ping_interval=20, ping_timeout=20) as server:
        bound = sorted({s.getsockname()[1] for s in server.sockets})
        log.info("listening on %s, port %s", ", ".join(hosts), ", ".join(map(str, bound)))
        if ready:
            ready(bound[0], stop)
        await done
    await portal.close()
