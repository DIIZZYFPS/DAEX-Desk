"""The Portal's endpoints: /v1/stream (WebSocket), /v1/health, /v1/sessions, /v1/devices, /v1/usage and /v1/model (HTTP),
and on the next port the desktop's model for paired devices (model.py).

A connection starts with the client's hello, which names a session to follow: a session id,
or `new` for one of its own (each TUI window starts one), or else the latest session of that
surface kind, started with no project open if there is none. A session nobody follows rests:
its agent ends and it is kept, to be followed again by id. A session is a conversation, not a folder: any client that may chat opens one of the
listed projects in it (project.open, projects.py). Only this machine may name a folder in its
hello (`root`), which opens it as a project. The agent's settings are the config's
(daexconfig.py): when the file changes, each session's agent restarts before its next turn,
never during one. The Portal answers
with its own hello (id 0), then the logged events after `since`, then everything live.

Devices that are refused for having no record are kept as pairing requests (pairing.py) and
shown to this machine's clients, which answer with device.decision.
"""

import asyncio
import json
import logging
import os
import signal
import sys
import time
from datetime import date, timedelta
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

import agents
import budget
import daexconfig
import events
import memory_store
import projects
import worktree

from . import places
from .announce import PortalAnnouncer
from .auth import DISCORD, Caller, Gate, Refused, tailnet_addresses
from .config import DEFAULT_PORT, REPO, Device, Settings, load_devices, local_token, save_devices, state_dir
from .log import Log
from .model import ModelProxy, describe
from .pairing import Pairing
from .sessions import Connection, Session, new_row
from .team import Team, name_of, title as team_title

log = logging.getLogger("portal")
HELLO_TIMEOUT = 10.0
PLACE_CHANGED = "what this place may do changed"
TITLE = 80  # characters of a name given to a session
WATCH_EVERY = 5.0  # how often pairing requests are checked against the device records
REST_AFTER = 60.0  # how long nobody follows a session before its agent ends
CONFIG_EVERY = 2.0  # how often the config file is looked at for changes
# What each client event needs the caller to be allowed.
NEEDS = {events.MESSAGE_USER: "chat", events.SESSION_NEW: "chat", events.TURN_CONTROL: "chat",
         events.PROJECT_OPEN: "chat", events.APPROVAL_DECISION: "approve",
         events.MODE_SET: "approve",  # auto mode approves ahead, so it needs the same
         # another agent acts under its own settings, which may ask nobody
         events.WORKER_START: "approve", events.WORKER_LAND: "approve", events.BUDGET_SET: "approve",
         events.TEAM_SAY: "chat"}  # and approve to speak to a worker (team.client_say)


# A gated session (places.py) only answers: whoever follows it, from wherever.
NOT_GATED = {events.PROJECT_OPEN, events.MODE_SET, events.WORKER_START, events.WORKER_LAND, events.BUDGET_SET,
             events.TEAM_OPEN, events.TEAM_SAY}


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
        self.pairing = Pairing()
        self.model_port: int | None = None  # where the model is lent (model.py), once listening
        self.started = events.now()
        self.code = code_version()  # the checkout it runs, so `daex doctor` can tell it is stale
        self._config_seen = _config_mtime()
        self._tasks: set[asyncio.Task] = set()  # held until done, or they could be collected
        self.team = Team(self)

    # ---- HTTP, and the check before a WebSocket opens ----
    async def process_request(self, connection: ServerConnection, request):
        url = urlsplit(request.path)
        if url.path == "/v1/health":
            return _json(connection, HTTPStatus.OK, self.health())
        if url.path not in ("/v1/stream", "/v1/sessions", "/v1/devices", "/v1/usage", "/v1/model"):
            return _json(connection, HTTPStatus.NOT_FOUND, {"error": "not found"})
        try:
            caller = await self.gate.check(connection.remote_address[0], request.headers,
                                           parse_qs(url.query))
        except Refused as exc:
            reason = exc.reason
            if exc.unknown:
                reason = self.knocked(exc.unknown) or reason
            log.info("refused %s: %s", connection.remote_address[0], reason)
            return _json(connection, HTTPStatus(exc.status), {"error": reason})
        if url.path == "/v1/sessions":
            return _json(connection, HTTPStatus.OK, {"sessions": self.listing()})
        if url.path == "/v1/model":
            return await self.model_info(connection, request, caller)
        if url.path == "/v1/usage":
            if caller.who not in ("local", DISCORD):
                return _json(connection, HTTPStatus.FORBIDDEN, {"error": "only this machine"})
            return _json(connection, HTTPStatus.OK, self.usage((parse_qs(url.query).get("session") or [""])[0]))
        if url.path == "/v1/devices":
            if caller.who not in ("local", DISCORD):
                return _json(connection, HTTPStatus.FORBIDDEN, {"error": "only this machine"})
            return _json(connection, HTTPStatus.OK, {
                "pending": [k.data() for k in self.pairing.pending()],
                "devices": [{**d.__dict__, "connected": sum(c.who == d.name for c in self.connections())}
                            for d in load_devices()]})
        self._callers[id(connection)] = caller
        return None  # go on and open the WebSocket

    # ---- the model, lent to devices ----
    async def model_info(self, connection, request, caller: Caller):
        """Where a device reaches the desktop's model, and what it is (discovery)."""
        if "chat" not in caller.may:
            return _json(connection, HTTPStatus.FORBIDDEN, {"error": f"{caller.who} may not use the model"})
        upstream = self.settings().lent_upstream()
        if not self.model_port or not upstream:
            return _json(connection, HTTPStatus.SERVICE_UNAVAILABLE, {"error": "the model is not lent here"})
        # The address the device used to reach this port (a MagicDNS name, an IP) reaches the next.
        host = request.headers.get("Host", "127.0.0.1")
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 or host.startswith("[") else host
        info = await describe(upstream, self.settings().lent_key)
        return _json(connection, HTTPStatus.OK, {
            "base": f"http://{host}:{self.model_port}/v1", "port": self.model_port, "path": "/v1",
            "api": "openai", **info})

    # ---- devices asking to connect ----
    def knocked(self, unknown: dict) -> str | None:
        """An unknown tailnet device was refused: keep its request and show it here.
        Returns the refusal to give it instead, if the user already turned it away."""
        node = unknown["node"]
        if self.pairing.is_denied(node):
            return f"{node} was turned away on the desktop"
        knock = self.pairing.knock(node, unknown.get("login"), unknown["address"])
        if knock:
            log.info("%s (%s) asks to connect", node, unknown["address"])
            self.tell_local(events.DEVICE_REQUEST, knock.data())
        return None

    def health(self) -> dict:
        """Open to anyone who can reach it: nothing private. `busy` is what a restart would cut."""
        busy = sum(len(s.pending) for s in self.sessions.values())
        waiting = sum(len(self.log.pending_approvals(s.row.id)) for s in self.sessions.values())
        return {"ok": True, "v": events.V, **self.code, "started": self.started,
                "pid": os.getpid(), "busy": busy, "approvals": waiting,
                "config": self.settings().signature}

    async def apply_config(self) -> None:
        """The config changed: each session's agent restarts with it, after any turn running."""
        settings = self.settings()
        for session in list(self.sessions.values()):
            if _differs(session.settings, settings):
                log.info("%s: the settings changed; its agent restarts", session.row.id)
                await session.restart(settings)
            elif session.row.place and session.gate != places.gate(daexconfig.load(), session.row.place):
                log.info("%s: what its place may do changed; its agent restarts", session.row.id)
                await session.restart(settings)
        cfg = daexconfig.load()
        for connection in self.connections():
            if connection.place and connection.access != places.access(cfg, connection.place):
                connection.closing = PLACE_CHANGED
                connection.put(None)

    async def watch_config(self) -> None:
        while True:
            await asyncio.sleep(CONFIG_EVERY)
            seen = _config_mtime()
            if seen != self._config_seen:
                self._config_seen = seen
                try:
                    await self.apply_config()
                except Exception:  # a broken config must not stop the Portal
                    log.exception("applying the changed config failed")

    def tell_local(self, kind: str, data: dict) -> None:
        """A notice for this machine's clients, whichever session they follow."""
        for session in self.sessions.values():
            for c in list(session.connections.values()):
                if c.who == "local":
                    c.put(notice(kind, data, session.stream))

    def decide_device(self, connection: Connection, data: dict) -> dict | None:
        """This machine lets a device in, or turns it away. A refusal to send back, or None."""
        if not manages(connection):
            return refusal("protocol", "only this machine may let devices connect")
        node, decision = str(data.get("node") or ""), data.get("decision")
        if decision not in ("allow", "deny") or not node:
            return refusal("protocol", "device.decision needs a node and allow or deny")
        if decision == "deny":
            if self.pairing.deny(node) is None:
                return refusal("conflict", f"{node} is not asking to connect")
            log.info("%s turned away", node)
            self.tell_local(events.DEVICE_DECISION, {"node": node, "decision": "denied", "by": connection.who})
            return None
        knock = self.pairing.take(node)
        if knock is None:
            return refusal("conflict", f"{node} is not asking to connect")
        may = ["chat", "read"] + (["approve"] if data.get("approve") else [])
        # The record names the Tailscale user too, so another tailnet's machine of the same
        # name is not let in by it.
        devices = [d for d in load_devices() if d.name.lower() != knock.node.lower()]
        devices.append(Device(name=knock.node, node=knock.node, login=knock.login, may=may))
        save_devices(devices)
        log.info("%s may now connect: %s", knock.node, ", ".join(may))
        self.tell_local(events.DEVICE_DECISION,
                        {"node": knock.node, "decision": "allowed", "by": connection.who, "may": may})
        return None

    def connections(self) -> list[Connection]:
        return [c for s in self.sessions.values() for c in s.connections.values()]

    def set_device(self, connection: Connection, data: dict) -> dict | None:
        """Change what a paired device may do, or remove it: at once, also where it is connected now.
        A refusal to send back, or None."""
        if not manages(connection):
            return refusal("protocol", "only this machine may change what devices may do")
        name, may = str(data.get("name") or ""), data.get("may")
        devices = load_devices()
        device = next((d for d in devices if d.name == name), None)
        if device is None:
            return refusal("conflict", f"there is no device called {name}")
        open_ = [c for c in self.connections() if c.who == name]
        if data.get("remove") is True:
            save_devices([d for d in devices if d is not device])
            self.pairing.deny(device.node)  # or it would ask again within seconds
            for c in open_:
                c.may = set()
                c.closing = "this device was removed"
                c.put(None)
            log.info("%s removed; %d connection(s) closed", name, len(open_))
            return None
        if not isinstance(may, list) or not set(map(str, may)) <= {"chat", "read", "approve"}:
            return refusal("protocol", "device.set needs remove, or may: a list of chat, read and approve")
        device.may = [m for m in ("chat", "read", "approve") if m in may or m == "read"]  # whoever connects can read
        save_devices(devices)
        for c in open_:
            c.may = set(device.may)
        log.info("%s may now: %s", name, ", ".join(device.may))
        return None

    def rename(self, connection: Connection, data: dict) -> dict | None:
        wanted, title = str(data.get("session") or ""), " ".join(str(data.get("title") or "").split())[:TITLE]
        if not manages(connection):
            return refusal("protocol", "only this machine may rename a session")
        if not title:
            return refusal("protocol", "session.rename needs a title")
        if self.log.session(wanted) is None:
            return refusal("conflict", f"no session {wanted}")
        self.log.set_title(wanted, title)
        if wanted in self.sessions:
            self.sessions[wanted].row.title = title
        return None

    async def watch_pairing(self) -> None:
        """Settle requests that were answered from the command line, or that went quiet."""
        while True:
            await asyncio.sleep(WATCH_EVERY)
            known = {d.node.lower() for d in load_devices()}
            for knock in self.pairing.pending():
                if knock.node.lower() in known:
                    self.pairing.take(knock.node)
                    self.tell_local(events.DEVICE_DECISION,
                                    {"node": knock.node, "decision": "allowed", "by": "cli"})
            for knock in self.pairing.stale():
                self.tell_local(events.DEVICE_DECISION,
                                {"node": knock.node, "decision": "gone", "by": "core"})

    async def rest_idle(self) -> None:
        """End the agents of sessions nobody has followed for a while. One where nothing was
        ever asked leaves no trace: it was a window opened and closed."""
        for row in self.log.sessions():  # left by a Portal that stopped before it got to them
            if row.active < time.time() - 86_400 and self._never_used(row):
                self._drop(row)
        while True:
            await asyncio.sleep(min(WATCH_EVERY, REST_AFTER))
            for session in list(self.sessions.values()):
                if not session.idle:
                    session.idle_since = None
                    continue
                if session.idle_since is None:
                    session.idle_since = time.monotonic()
                if time.monotonic() - session.idle_since < REST_AFTER:
                    continue
                try:
                    if session.running:
                        log.info("%s rests: nobody follows it", session.row.id)
                        await session.rest()
                    if session.idle and not session.running and self._never_used(session.row):
                        self.sessions.pop(session.row.id, None)
                        self._drop(session.row)
                except Exception:  # one session's trouble must not stop the others' rest
                    log.exception("resting %s failed", session.row.id)

    def _never_used(self, row) -> bool:
        return not row.title and not self.log.asked(row.id)

    def _drop(self, row) -> None:
        self.log.remove_session(row.id)
        Path(row.memory).unlink(missing_ok=True)

    async def delete_session(self, session_id: str) -> None:
        """Erase a session: its log, its window and its conversation in the store. The record of
        approvals stays: it is the audit trail."""
        row, live = self.log.session(session_id), self.sessions.pop(session_id, None)
        if row is None:
            return
        self.team.leaves(row)
        self.log.remove_session(session_id)  # gone from the list at once
        if live:
            row = live.row
            await live.delete()
        if row.worktree:
            kept = await asyncio.to_thread(worktree.remove, Path(row.root), Path(row.worktree), row.branch, row.agent)
            if kept:
                log.info("%s: its work had not landed, so %s stays", session_id, kept)
        Path(row.memory).unlink(missing_ok=True)  # after its agent, which may write it last
        others = {r.conversation for r in self.log.sessions()}
        for store in places.stores(row.place) if row.place else [state_dir() / "memory.db"]:
            await asyncio.to_thread(memory_store.erase, store, row.id, row.conversation, others)
        log.info("%s deleted", session_id)

    def listing(self) -> list[dict]:
        out = []
        listed, rows = projects.load(), self.log.sessions()
        spending = self.team.spending(rows)
        for row in rows:
            live = self.sessions.get(row.id)
            out.append({"session": row.id, "conversation": row.conversation, "surface": row.surface,
                        "root": row.root, "active": row.active, "title": row.title, "mode": row.mode,
                        "project": _project_name(row.root, listed), "place": row.place,
                        "agent": row.agent, "parent": row.parent, "role": row.role, "branch": row.branch,
                        "name": name_of(row) if row.agent else "icarus",
                        "running": bool(live and live.running),
                        # what it is at, with or without a window: questions being answered, the
                        # latest step, and the first approval it waits for
                        "busy": len(live.pending) if live else 0, "doing": live.doing if live else "",
                        "waiting": next((e["data"]["summary"] for e in self.log.pending_approvals(row.id)), ""),
                        **spending.get(row.id, {}),
                        "followers": len(live.connections) if live else 0,
                        "last": self.log.last(f"session:{row.id}")})
        return out

    def usage(self, session_id: str) -> dict:
        """What a chat and its agents used, and what was used today and this week by all that are kept."""
        logged, today = self.log.usage(), date.today()
        week = (today - timedelta(days=6)).isoformat()

        def total(days) -> dict:
            days = list(days)
            return {k: sum(d[k] for d in days) for k in ("input", "cached", "output")}

        every = [(day, used) for days in logged.values() for day, used in days.items()]
        out = {"today": total(u for day, u in every if day == today.isoformat()),
               "week": total(u for day, u in every if day >= week),
               "days": len({day for day, _ in every if day >= week}), "chat": None, "agents": [], "used": "", "budget": ""}
        row = self.log.session(session_id) if session_id else None
        if row:
            chat = self.team.top(self.team._session(row.id))
            used, (limit, _) = self.team.used(chat), self.team._limits(chat.row)
            out |= {"chat": total(logged.get(f"session:{chat.row.id}", {}).values()),
                    "used": budget.words(used) if used else "", "budget": budget.against(used, limit),
                    "agents": [{"name": name_of(s.row), "title": team_title(s.row), "used": budget.words(s.spent) if s.spent else "",
                                "busy": bool(s.pending)} for s in self.team.under(chat)]}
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
        if caller.who == DISCORD:
            connection.place = str(hello["place"])
            connection.access = places.access(daexconfig.load(), connection.place)
            if connection.access.gated:
                connection.may = {"chat", "read"}
        gated = bool(session.row.place)  # nothing of the user's is said of it
        since = hello.get("since")
        info = session.info
        last = self.log.last(session.stream)
        listed = projects.load()
        connection.put(notice(events.HELLO, {
            "session": session.row.id, "conversation": session.row.conversation,
            "surface": session.row.surface, "root": session.row.root or None,
            "project": _project_name(session.row.root, listed),
            "projects": [] if gated else [{"name": p.name, "root": p.root} for p in listed],
            "restored": int(info.get("restored", 0)), "endpoint": str(info.get("endpoint") or ""),
            **({"model": info["model"]} if isinstance(info.get("model"), dict) else {}),
            "budget": int(info.get("budget") or session.settings.budget),
            "max_turns": session.settings.max_turns,
            "hands": list(info.get("hands") or session.settings.hands), "mode": session.row.mode,
            "turns": sorted(session.pending),
            **({"agent": info["agent"]} if isinstance(info.get("agent"), dict) else {}),
            **({"parent": session.row.parent, "branch": session.row.branch} if session.row.agent else {}),
            "agents": [] if gated else [{"name": a.name, "title": a.title, "installed": a.installed} for a in agents.load()],
            "connection": connection.id, "last": last}, session.stream))
        session.attach(connection, since if isinstance(since, int) else None)
        if caller.who == "local":  # devices still waiting for an answer
            for knock in self.pairing.pending():
                connection.put(notice(events.DEVICE_REQUEST, knock.data(), session.stream))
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
        if connection.closing:
            await ws.close(1008, connection.closing)

    def _later(self, work) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("a session's task failed", exc_info=task.exception())

    async def receive(self, session: Session, connection: Connection, raw) -> None:
        try:
            event = events.parse(raw if isinstance(raw, str) else raw.decode())
        except (events.ProtocolError, UnicodeDecodeError) as exc:
            return connection.put(refusal("protocol", str(exc), session.stream))
        if event["type"] == events.HELLO:
            return connection.put(refusal("protocol", "this connection has already said hello",
                                          session.stream))
        if connection.place and connection.access != places.access(daexconfig.load(), connection.place):
            connection.closing = PLACE_CHANGED  # it connects again, under the new rules
            return connection.put(None)
        if event["type"] in NOT_GATED and session.row.place:
            return connection.put(refusal("protocol", "this conversation belongs to a chat server: it can only be asked things",
                                          session.stream))
        need = NEEDS.get(event["type"])
        if need and need not in connection.may:
            return connection.put(refusal("protocol", f"{connection.who} may not {need}",
                                          session.stream))
        if event["type"] == events.DEVICE_DECISION:  # the Portal's own business, not the agent's
            refused = self.decide_device(connection, event["data"])
            return connection.put(refused) if refused else None
        if event["type"] in (events.DEVICE_SET, events.SESSION_RENAME):
            act = self.set_device if event["type"] == events.DEVICE_SET else self.rename
            refused = act(connection, event["data"])
            return connection.put(refused) if refused else None
        if event["type"] == events.SESSION_DELETE:
            wanted = str(event["data"].get("session") or "")
            if not manages(connection):
                return connection.put(refusal("protocol", "only this machine may delete a session", session.stream))
            if self.log.session(wanted) is None:
                return connection.put(refusal("conflict", f"no session {wanted}", session.stream))
            return self._later(self.delete_session(wanted))
        # These take a while (git, an agent starting): the connection goes on meanwhile.
        if event["type"] == events.WORKER_START:
            return self._later(self.team.client_start(session, connection, event["data"]))
        if event["type"] == events.WORKER_LAND:
            return self._later(self.team.client_land(session, connection))
        if event["type"] == events.BUDGET_SET:
            return self.team.client_budget(session, connection, event["data"])
        if event["type"] == events.TEAM_OPEN:
            return self.team.client_open(session, connection, event["data"])
        if event["type"] == events.TEAM_SAY:
            return self._later(self.team.client_say(session, connection, event["data"]))
        if session.row.agent and event["type"] == events.MESSAGE_USER and "approve" not in connection.may:
            return connection.put(refusal("protocol", f"{connection.who} may not direct an agent", session.stream))
        if event["type"] == events.MESSAGE_USER:
            self.team.heard(session)
        if event["type"] == events.APPROVAL_DECISION:  # one of its agents may be who asks
            if self.team.decide_budget(connection, event["data"]):
                return None
            session = self.team.asked_by(session, event["data"].get("id"))
        try:
            if event["type"] == events.MODE_SET:
                return await self.team.set_mode(session, connection, event)
            await session.send(connection, event)
        except ValueError as exc:  # a project that is not one of the user's
            connection.put(refusal("protocol", str(exc), session.stream))
        except RuntimeError as exc:
            connection.put(refusal("internal", str(exc), session.stream))

    # ---- which session a hello follows ----
    async def choose(self, caller: Caller, hello: dict) -> Session:
        surface = str(hello.get("surface", "text"))
        caps = hello.get("caps") if isinstance(hello.get("caps"), dict) else {}
        local = caller.who == "local"
        if hello.get("agent") and not local:  # older TUIs sent settings; they are the config's now
            raise ValueError("only this machine can set the agent's settings")
        settings = self.settings()

        row, open_root = None, None
        if (caller.who == DISCORD) != bool(hello.get("place")):
            raise ValueError("a place is named by the program that speaks for a chat platform, and by no other")
        if hello.get("place"):
            place = str(hello["place"])
            rules = places.access(daexconfig.load(), place)
            if rules.level == "off":
                raise ValueError("nobody is answered in this place: daex portal discord says which are")
            if rules.gated:
                # Its own session and no other, whatever else the hello asks for.
                row = self.log.at(place) or new_row(self.log, surface, places.root(rules), adopt=False, place=place, mode="read",
                                                    title=" ".join(str(hello.get("title") or place).split())[:TITLE])
                hello = {}
        if hello.get("root"):
            # This machine names a folder: it becomes a project, opened in the conversation.
            if not local:
                raise ValueError("only this machine can choose the folder")
            folder = Path(str(hello["root"])).expanduser().resolve()
            if not folder.is_dir():
                raise ValueError(f"{folder} is not a folder")
            open_root = (projects.find(str(folder)) or projects.add(folder)).root
        if hello.get("new") and "chat" not in caller.may:
            raise ValueError(f"{caller.who} may not start a session")
        if row is not None:
            pass
        elif hello.get("session"):
            row = self.log.session(str(hello["session"]))
            if row is None:
                raise LookupError(f"no session {hello['session']}")
        elif hello.get("new"):
            row = new_row(self.log, surface, open_root or "", adopt=False)
        else:
            row = self.log.find(surface)
            if row is None:  # the first conversation: with the named folder open, or none
                row = new_row(self.log, surface, open_root or "")
        if open_root and Path(row.root or "/nonexistent").resolve() == Path(open_root).resolve():
            open_root = None  # already open

        session = self.sessions.get(row.id)
        if session is not None:
            session.idle_since = None  # somebody is coming: not now
        if session is None:
            session = self.sessions[row.id] = Session(row, settings, caps, self.log, self.team)
            await session.start()
        elif _differs(session.settings, settings):
            await session.restart(settings)
        elif not session.running:
            await session.start()
        if session.deleted:
            raise LookupError(f"no session {row.id}")
        if open_root:  # after any turn already running, as a question would be
            session.open(open_root, caller.who)
        return session

    async def close(self) -> None:
        await asyncio.gather(*(s.stop() for s in self.sessions.values()), return_exceptions=True)
        self.log.close()


def manages(connection: Connection) -> bool:
    """This machine, or its owner from a place with full access."""
    return connection.who == "local" or (connection.who == DISCORD and "manage" in connection.may)


def _project_name(root: str, listed: list) -> str | None:
    if not root:
        return None
    found = projects.find(root, listed)
    return found.name if found else projects.name_for(root)


def _differs(a: Settings, b: Settings) -> bool:
    return (a.signature, a.budget, a.max_turns, a.hands) != (b.signature, b.budget, b.max_turns, b.hands)


def _config_mtime() -> float | None:
    try:
        return daexconfig.config_file().stat().st_mtime
    except OSError:
        return None


def code_version() -> dict:
    """The commit this checkout is at and whether it had changes, read once at start."""
    import subprocess
    no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}

    def git(*args) -> str:
        try:
            return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                                  timeout=5, **no_window).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    commit = git("rev-parse", "HEAD")
    return {"commit": commit or None, "dirty": bool(git("status", "--porcelain", "--untracked-files=no")) if commit else None,
            "code": code_hash()}


def code_hash() -> str:
    """A hash of the agent's own source files, so uncommitted edits count as a new version."""
    import hashlib

    h = hashlib.sha256()
    for path in sorted([*REPO.glob("*.py"), *(REPO / "portal").glob("*.py"), REPO / "schema/v1/events.json"]):
        try:
            h.update(path.name.encode() + b"\0" + path.read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:16]


def _json(connection: ServerConnection, status: HTTPStatus, body: dict):
    response = connection.respond(status, json.dumps(body) + "\n")
    response.headers["Content-Type"] = "application/json"
    return response


async def keep_bot() -> None:
    """Run the Discord bot where no systemd unit does: it starts and ends with the Portal all the same."""
    from . import discord_bot, discord_setup
    proc, wait = None, 5
    try:
        while True:
            if discord_setup.unit_path().exists() or not daexconfig.load()["discord"]["token"]:
                await asyncio.sleep(CONFIG_EVERY)
                continue
            began, seen = time.monotonic(), _config_mtime()
            import subprocess
            with open(state_dir() / "discord.log", "a", encoding="utf-8") as out:  # the bot keeps its own copy
                no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "portal", "discord", "run", "--parent", str(os.getpid()), cwd=REPO,
                    stdin=asyncio.subprocess.DEVNULL, stdout=out, stderr=out, **no_window,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})
            ended = asyncio.create_task(proc.wait())
            while not ended.done():
                await asyncio.wait({ended}, timeout=CONFIG_EVERY)
                if discord_setup.unit_path().exists() and proc.returncode is None:  # set up meanwhile: two would both answer
                    proc.terminate()
            log.info("the Discord bot ended with %s", ended.result())
            wait = 5 if time.monotonic() - began > 300 else min(wait * 2, 300)
            if ended.result() == discord_bot.GIVE_UP:  # until something is changed
                while _config_mtime() == seen:
                    await asyncio.sleep(CONFIG_EVERY)
            else:
                await asyncio.sleep(wait)
    finally:
        if proc and proc.returncode is None:
            proc.terminate()


async def run(port: int = DEFAULT_PORT, local_only: bool = False, db: Path | None = None,
              ready=None, handle_signals: bool = True, gate=None, model_port: int | None = None,
              with_bot: bool = False) -> None:
    """Serve until SIGTERM or SIGINT. Listens on localhost and the Tailscale addresses only.

    `ready(port, stop)` is called once listening; calling `stop()` from any thread ends it.
    The model is lent on `model_port`, the port after `port` by default (0: any free port).
    """
    loop = asyncio.get_running_loop()
    hosts = ["127.0.0.1"] + ([] if local_only else await tailnet_addresses())
    log_ = Log(db or state_dir() / "portal.db")
    log_.close_open_approvals()
    portal = Portal(log_, gate or Gate(local_token()))
    done = loop.create_future()
    watcher = asyncio.create_task(portal.watch_pairing())
    config_watcher = asyncio.create_task(portal.watch_config())
    rester = asyncio.create_task(portal.rest_idle())
    counter = asyncio.create_task(portal.team.watch_budgets())

    def stop() -> None:
        loop.call_soon_threadsafe(lambda: done.done() or done.set_result(None))

    if handle_signals:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop)
            except (NotImplementedError, AttributeError):  # Windows: asyncio has no signal handlers
                try:
                    signal.signal(sig, lambda *_: stop())
                except (ValueError, OSError):
                    pass
    async with serve(portal.handler, hosts, port, process_request=portal.process_request,
                     max_size=2**20, ping_interval=20, ping_timeout=20) as server:
        bound = sorted({s.getsockname()[1] for s in server.sockets})
        log.info("listening on %s, port %s", ", ".join(hosts), ", ".join(map(str, bound)))
        proxy = ModelProxy(portal.gate, lambda: portal.settings(), portal.knocked)
        lent = await asyncio.start_server(
            proxy.handle, hosts, model_port if model_port is not None else (port + 1 if port else 0),
            limit=2**16)
        portal.model_port = lent.sockets[0].getsockname()[1]
        log.info("lending the model on port %s", portal.model_port)
        announcer = None if local_only else await PortalAnnouncer.start(bound[0])
        if ready:
            ready(bound[0], stop)
        bot = asyncio.create_task(keep_bot()) if with_bot else None
        await done
        if bot:
            bot.cancel()
        if announcer:
            await announcer.close()
        lent.close()
    watcher.cancel()
    config_watcher.cancel()
    rester.cancel()
    counter.cancel()
    await portal.close()
