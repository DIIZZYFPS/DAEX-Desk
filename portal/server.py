"""The Portal's endpoints: /v1/stream (WebSocket), /v1/health, /v1/sessions and /v1/model (HTTP),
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
import time
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

import agents
import daexconfig
import events
import memory_store
import projects
import worktree

from .auth import Caller, Gate, Refused, tailnet_addresses
from .config import DEFAULT_PORT, REPO, Device, Settings, load_devices, local_token, save_devices, state_dir
from .log import Log, title_of
from .model import ModelProxy, describe
from .pairing import Pairing
from .sessions import Connection, Session, new_row, resolve_project

log = logging.getLogger("portal")
HELLO_TIMEOUT = 10.0
WATCH_EVERY = 5.0  # how often pairing requests are checked against the device records
REST_AFTER = 60.0  # how long nobody follows a session before its agent ends
CONFIG_EVERY = 2.0  # how often the config file is looked at for changes
# What each client event needs the caller to be allowed.
NEEDS = {events.MESSAGE_USER: "chat", events.SESSION_NEW: "chat", events.TURN_CONTROL: "chat",
         events.PROJECT_OPEN: "chat", events.APPROVAL_DECISION: "approve",
         events.MODE_SET: "approve",  # auto mode approves ahead, so it needs the same
         # another agent acts under its own settings, which may ask nobody
         events.WORKER_START: "approve", events.WORKER_LAND: "approve"}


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
        self._starting = 0  # workers being started, which count against the limit already

    # ---- HTTP, and the check before a WebSocket opens ----
    async def process_request(self, connection: ServerConnection, request):
        url = urlsplit(request.path)
        if url.path == "/v1/health":
            return _json(connection, HTTPStatus.OK, self.health())
        if url.path not in ("/v1/stream", "/v1/sessions", "/v1/devices", "/v1/model"):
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
        if url.path == "/v1/devices":
            if caller.who != "local":
                return _json(connection, HTTPStatus.FORBIDDEN, {"error": "only this machine"})
            return _json(connection, HTTPStatus.OK, {
                "pending": [k.data() for k in self.pairing.pending()],
                "devices": [d.__dict__ for d in load_devices()]})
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
        if connection.who != "local":
            return refusal("protocol", "only this machine may let devices connect")
        node, decision = str(data.get("node") or ""), data.get("decision")
        if decision not in ("allow", "deny") or not node:
            return refusal("protocol", "device.decision needs a node and allow or deny")
        if decision == "deny":
            if self.pairing.deny(node) is None:
                return refusal("conflict", f"{node} is not asking to connect")
            log.info("%s turned away", node)
            self.tell_local(events.DEVICE_DECISION, {"node": node, "decision": "denied", "by": "local"})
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
                        {"node": knock.node, "decision": "allowed", "by": "local", "may": may})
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
        await asyncio.to_thread(memory_store.erase, state_dir() / "memory.db", row.id,
                                row.conversation, others)
        log.info("%s deleted", session_id)

    def listing(self) -> list[dict]:
        out = []
        listed = projects.load()
        for row in self.log.sessions():
            live = self.sessions.get(row.id)
            out.append({"session": row.id, "conversation": row.conversation, "surface": row.surface,
                        "root": row.root, "active": row.active, "title": row.title, "mode": row.mode,
                        "project": _project_name(row.root, listed),
                        "agent": row.agent, "parent": row.parent, "role": row.role, "branch": row.branch,
                        "running": bool(live and live.running),
                        # what it is at, with or without a window: questions being answered, the
                        # latest step, and the first approval it waits for
                        "busy": len(live.pending) if live else 0, "doing": live.doing if live else "",
                        "waiting": next((e["data"]["summary"] for e in self.log.pending_approvals(row.id)), ""),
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
        listed = projects.load()
        connection.put(notice(events.HELLO, {
            "session": session.row.id, "conversation": session.row.conversation,
            "surface": session.row.surface, "root": session.row.root or None,
            "project": _project_name(session.row.root, listed),
            "projects": [{"name": p.name, "root": p.root} for p in listed],
            "restored": int(info.get("restored", 0)), "endpoint": str(info.get("endpoint") or ""),
            **({"model": info["model"]} if isinstance(info.get("model"), dict) else {}),
            "budget": int(info.get("budget") or session.settings.budget),
            "max_turns": session.settings.max_turns,
            "hands": list(info.get("hands") or session.settings.hands), "mode": session.row.mode,
            "turns": sorted(session.pending),
            **({"agent": info["agent"]} if isinstance(info.get("agent"), dict) else {}),
            **({"parent": session.row.parent, "branch": session.row.branch} if session.row.agent else {}),
            "agents": [{"name": a.name, "title": a.title, "installed": a.installed} for a in agents.load()],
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

    # ---- workers: other agents, each in a session and a copy of the project of its own ----
    def working(self) -> int:
        return self._starting + sum(1 for s in self.sessions.values() if s.row.agent and s.pending)

    async def start_worker(self, session: Session, connection: Connection, data: dict) -> None:
        """Hand a task to another agent: a session of its own, told of in the one it came from."""
        task = str(data.get("task") or "").strip()

        def refuse(why: str) -> None:
            connection.put(notice(events.WORKER_STATUS, {"session": None, "state": "failed", "text": why,
                                                         "agent": str(data.get("agent") or "")}, session.stream))
        cfg = daexconfig.load()
        specs = agents.load(cfg)
        spec = agents.find(data.get("agent"), specs)
        if spec is None:
            return refuse(f"There is no agent called {data.get('agent')}. There are: {', '.join(s.name for s in specs)}.")
        if not spec.installed:
            return refuse(f"{spec.title} is not installed here ({spec.command[0]})." + (f" {spec.install}" if spec.install else ""))
        if not task:
            return refuse(f"{spec.title} needs a task.")
        try:
            root = resolve_project(data["project"], connection.who == "local") if data.get("project") else session.row.root
        except ValueError as exc:
            return refuse(f"{str(exc)[:1].upper()}{str(exc)[1:]}.")
        if not root:
            return refuse("No project is open: /project opens the one it should work on.")
        most = agents.limit(cfg)
        if most and self.working() >= most:
            return refuse(f"{most} agents are at work already, the most workers.max allows. "
                          "Wait for one, or raise it: daex config set workers.max N (0: no limit).")
        mode = data.get("mode") if data.get("mode") in ("read", "ask", "auto") else session.row.mode
        copy = worker = None
        self._starting += 1
        try:
            copy = await asyncio.to_thread(worktree.create, Path(root), f"{spec.name}-{events.new_id('w')[2:]}",
                                           int(cfg["workers"].get("copyMB") or 0))
            row = new_row(self.log, "worker", root, adopt=False, title=title_of(task), mode=mode, agent=spec.name,
                          parent=session.row.parent if session.row.agent else session.row.id, role="worker",
                          worktree=str(copy.path), branch=copy.branch)
            worker = self.sessions[row.id] = Session(row, self.settings(), {}, self.log)
            await worker.start()
            worker.ask(task)
        except (worktree.WorktreeError, RuntimeError, OSError) as exc:
            if worker:
                await self.delete_session(worker.row.id)
            elif copy:
                await asyncio.to_thread(worktree.remove, Path(root), copy.path, copy.branch)
            log.info("%s was not started: %s", spec.name, exc)
            return refuse(f"{str(exc)[:1].upper()}{str(exc)[1:]}.")
        finally:
            self._starting -= 1
        log.info("%s: %s started %s", row.id, connection.who, spec.name)
        missing = (f"\nIts copy is your last commit: {copy.uncommitted} uncommitted change(s) are not in it."
                   if copy.uncommitted else
                   "\nThe folder is not under git (or has no commit), so it works in a plain copy." if copy.plain else "")
        session.say(events.WORKER_STATUS, session=row.id, agent=spec.name, state="working", task=task,
                    branch=copy.branch, text=f"{spec.title} is on it: {row.title}{missing}")

    async def land_worker(self, session: Session, connection: Connection) -> None:
        row = session.row
        said = {"session": row.id, "agent": row.agent, "state": "failed"}
        if not row.agent or session.pending:
            why = "It is still working: land it when it is done." if row.agent else "This is not an agent's session: there is nothing to land."
            return connection.put(notice(events.WORKER_STATUS, {**said, "text": why}, session.stream))
        try:
            landed, text = await asyncio.to_thread(worktree.land, Path(row.root), Path(row.worktree), row.branch, row.agent)
        except worktree.WorktreeError as exc:
            landed, text = False, f"Not landed: {exc}."
        session.say(events.WORKER_STATUS, **{**said, "state": "landed" if landed else "failed"}, text=text)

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
        if event["type"] == events.DEVICE_DECISION:  # the Portal's own business, not the agent's
            refused = self.decide_device(connection, event["data"])
            return connection.put(refused) if refused else None
        if event["type"] == events.SESSION_DELETE:
            wanted = str(event["data"].get("session") or "")
            if connection.who != "local":
                return connection.put(refusal("protocol", "only this machine may delete a session", session.stream))
            if self.log.session(wanted) is None:
                return connection.put(refusal("conflict", f"no session {wanted}", session.stream))
            return self._later(self.delete_session(wanted))
        # These take a while (git, an agent starting): the connection goes on meanwhile.
        if event["type"] == events.WORKER_START:
            return self._later(self.start_worker(session, connection, event["data"]))
        if event["type"] == events.WORKER_LAND:
            return self._later(self.land_worker(session, connection))
        if session.row.agent and event["type"] == events.MESSAGE_USER and "approve" not in connection.may:
            return connection.put(refusal("protocol", f"{connection.who} may not direct an agent", session.stream))
        try:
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
        if hello.get("session"):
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
            session = self.sessions[row.id] = Session(row, settings, caps, self.log)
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

    def git(*args) -> str:
        try:
            return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                                  timeout=5).stdout.strip()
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


async def run(port: int = DEFAULT_PORT, local_only: bool = False, db: Path | None = None,
              ready=None, handle_signals: bool = True, gate=None, model_port: int | None = None) -> None:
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

    def stop() -> None:
        loop.call_soon_threadsafe(lambda: done.done() or done.set_result(None))

    if handle_signals:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop)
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
        if ready:
            ready(bound[0], stop)
        await done
        lent.close()
    watcher.cancel()
    config_watcher.cancel()
    rester.cancel()
    await portal.close()
