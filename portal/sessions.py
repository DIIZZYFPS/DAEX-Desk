"""A session: one agent worker process and the connections following it (ADR-0003, section 2).

The worker is agent_stdio.py, speaking the event protocol on its stdin and stdout. It keeps
the turn rules (questions queue; a stop skips the queue). The session logs each of its events,
renumbered by the log, then sends it to every connection. A worker that dies is started
again for the next question, and picks up the conversation from its file.
"""

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from dataclasses import dataclass, field

import events
import projects

from .config import REPO, Settings, approvals_file, state_dir
from .log import Log, SessionRow

log = logging.getLogger("portal")
LEGACY_MEMORY = "agent-memory.json"  # the TUI's conversation file before the Portal


@dataclass
class Connection:
    id: str
    who: str
    may: set[str]
    surface: str
    outbox: "asyncio.Queue[dict | None]" = field(default_factory=asyncio.Queue)

    def put(self, event: dict) -> None:
        self.outbox.put_nowait(event)


class Session:
    def __init__(self, row: SessionRow, settings: Settings, caps: dict, log_: Log):
        self.row = row
        self.settings = settings
        self.caps = caps  # chosen once, by the hello that started it: picks the prompt fragment
        self.log = log_
        self.stream = f"session:{row.id}"
        self.connections: dict[str, Connection] = {}
        self.pending: set[int] = set()  # turns taken and not yet ended
        self.info: dict = {}  # the worker's own hello
        self._proc: asyncio.subprocess.Process | None = None
        self._ready: asyncio.Future | None = None
        self._lock = asyncio.Lock()
        self.stale = False  # the settings changed during a turn: restart once it is over
        self.last_turn = 0  # turns go on being numbered from here when the worker restarts

    # ---- the worker ----
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        async with self._lock:
            if self.running:
                return
            s = self.settings
            self._proc = await asyncio.create_subprocess_exec(
                sys.executable, "-u", str(REPO / "agent_stdio.py"),
                *(["--root", self.row.root] if self.row.root else []),  # none: no project open
                # The models, their keys and the embedder come from the config, read by the agent.
                "--budget", str(s.budget),
                "--max-turns", str(s.max_turns), "--memory", self.row.memory,
                "--session", self.row.id, "--conversation", self.row.conversation,
                "--store", str(state_dir() / "memory.db"),
                "--hands", ",".join(s.hands), "--approvals", str(approvals_file()),
                "--turns-from", str(self.last_turn),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self._ready = asyncio.get_running_loop().create_future()
            asyncio.create_task(self._read(self._proc))
            asyncio.create_task(self._drain(self._proc))
            self._write({"type": events.HELLO, "data": {"surface": self.row.surface, "caps": self.caps}})
            try:
                await asyncio.wait_for(asyncio.shield(self._ready), timeout=30)
            except asyncio.TimeoutError:
                raise RuntimeError("the agent did not start within 30 seconds") from None

    async def restart(self, settings: Settings) -> None:
        """New settings take effect for the next turn; a turn being answered is not cut short:
        the worker is restarted when the last one ends (see publish)."""
        self.settings = settings
        if not self.running:
            return
        if self.pending:
            self.stale = True
            return
        self.stale = False
        await self.stop()
        await self.start()

    async def stop(self) -> None:
        proc = self._proc
        if proc and proc.returncode is None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                proc.kill()

    def _write(self, event: dict) -> None:
        if self.running:
            self._proc.stdin.write((json.dumps({"v": events.V, **event}) + "\n").encode())

    async def _drain(self, proc) -> None:
        async for line in proc.stderr:
            log.debug("%s worker: %s", self.row.id, line.decode(errors="replace").rstrip())

    async def _read(self, proc) -> None:
        async for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == events.HELLO and self._ready and not self._ready.done():
                self.info = event.get("data", {})
                self._ready.set_result(True)
                continue
            data = event.get("data", {})
            if event.get("type") == events.ERROR and data.get("code") == "fatal":
                if self._ready and not self._ready.done():
                    self._ready.set_exception(RuntimeError(data.get("message", "the agent failed")))
                continue
            self.publish(event)
        # The worker is gone. Turns it was answering will get no answer: say so.
        code = await proc.wait()
        log.info("%s worker exited with %s", self.row.id, code)
        if self._ready and not self._ready.done():
            self._ready.set_exception(RuntimeError(f"the agent exited with {code}"))
        for turn in sorted(self.pending):
            self.publish(_error(self, turn, "internal", "the agent stopped while answering"))
        for request in self.log.pending_approvals(self.row.id):  # nobody can act on them now
            self.publish({"v": events.V, "id": 0, "ts": events.now(), "stream": self.stream,
                          "actor": events.SYSTEM, "type": events.APPROVAL_DECISION,
                          "data": {"id": request["data"]["id"], "turn": request["data"]["turn"],
                                   "decision": "cancelled", "by": "core", "connection": None,
                                   "always": False}})

    # ---- events out ----
    def publish(self, event: dict) -> None:
        """Log an event from the worker under this session's stream, then send it to all."""
        data = event.get("data", {})
        kind = event.get("type")
        if kind == events.MESSAGE_USER:
            self.pending.add(data.get("turn"))
            if isinstance(data.get("turn"), int):
                self.last_turn = max(self.last_turn, data["turn"])
        elif kind in (events.MESSAGE_FINAL, events.ERROR) and data.get("turn") is not None:
            self.pending.discard(data.get("turn"))
            if self.stale and not self.pending:
                asyncio.get_running_loop().create_task(self.restart(self.settings))
        if kind == events.ERROR and data.get("turn") is None:
            # Not part of any turn (a line the worker refused): for the moment, not the record.
            return self.broadcast({**self._envelope(event), "id": 0})
        if kind == events.SESSION_RESET:
            self.row.conversation = data.get("conversation", self.row.conversation)
        if kind == events.SESSION_PROJECT:  # a worker started again opens it at once
            self.row.root = data.get("root") or ""
            self.log.set_root(self.row.id, self.row.root)
        self.log.touch(self.row.id, self.row.conversation)
        logged = self.log.append(self._envelope(event))
        if kind == events.APPROVAL_REQUEST:
            self.log.add_approval(self.row.id, logged)
        elif kind == events.APPROVAL_DECISION:
            self.log.decide_approval(data)
        self.broadcast(logged)

    def _envelope(self, event: dict) -> dict:
        return {**event, "stream": self.stream,
                "scope": {"conversation": self.row.conversation, "visibility": "private"}}

    def broadcast(self, event: dict) -> None:
        for connection in list(self.connections.values()):
            connection.put(event)

    # ---- connections ----
    def attach(self, connection: Connection, since: int | None) -> int:
        """Follow this session from now, after the logged events since `since`. Returns the last id.

        Nothing awaits between reading the log and joining, so no event falls in between.
        """
        last = self.log.last(self.stream)
        # Requests still waiting reach every client that joins (ADR-0003 section 6): those
        # the replay below would not bring, because they are older than `since` or the client
        # starts from now.
        for event in self.log.pending_approvals(self.row.id):
            if since is None or event["id"] <= since:
                connection.put(event)
        if since is not None:
            for event in self.log.since(self.stream, since):
                connection.put(event)
        self.connections[connection.id] = connection
        return last

    def detach(self, connection: Connection) -> None:
        self.connections.pop(connection.id, None)

    def open(self, root: str | None, by: str) -> None:
        """Open a project in the conversation (the worker queues it behind any running turn)."""
        self._write({"type": events.PROJECT_OPEN, "data": {"project": root, "by": by}})

    async def send(self, connection: Connection, event: dict) -> None:
        """An event from a client, for the worker. Questions carry who asked."""
        data = dict(event.get("data") or {})
        data.pop("_turn", None)
        if event["type"] == events.MESSAGE_USER:
            data["connection"] = connection.id
        if event["type"] == events.APPROVAL_DECISION:  # the audit trail: who answered, from where
            data["by"], data["connection"] = connection.who, connection.id
        if event["type"] == events.PROJECT_OPEN:
            data = {"project": resolve_project(data.get("project"), connection.who == "local"),
                    "by": connection.who}
        if not self.running:
            await self.start()
        self._write({"type": event["type"], "data": data})


def resolve_project(wanted, local: bool) -> str | None:
    """The folder a project.open names: a listed project by name (or folder); None for none.
    This machine may also name any folder, which then joins the list."""
    if wanted in (None, "", "none"):
        return None
    wanted = str(wanted)
    found = projects.find(wanted)
    if found:
        return found.root
    if local and ("/" in wanted or wanted.startswith("~")):
        return projects.add(wanted).root  # raises ValueError if it is not a folder
    names = ", ".join(p.name for p in projects.load()) or "none yet"
    raise ValueError(f"no project called {wanted} (projects: {names})")


def _error(session: Session, turn, code: str, message: str) -> dict:
    return {"v": events.V, "id": 0, "ts": events.now(), "stream": session.stream,
            "actor": events.SYSTEM, "type": events.ERROR,
            "data": {"turn": turn, "code": code, "message": message}}


def new_row(log_: Log, surface: str, root: str) -> SessionRow:
    """A new session for this folder and surface kind, continuing the TUI's pre-Portal
    conversation if there is one for this folder."""
    session_id, conversation = events.new_id("s"), events.new_id("c")
    memory = state_dir() / "sessions" / f"{session_id}.json"
    memory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    legacy = state_dir() / LEGACY_MEMORY
    if surface == "text" and legacy.exists():
        try:
            if json.loads(legacy.read_text()).get("root") == root:
                shutil.copyfile(legacy, memory)
                memory.chmod(0o600)
                legacy.rename(legacy.with_suffix(".json.before-portal"))
        except (OSError, ValueError):
            pass
    now = time.time()
    row = SessionRow(session_id, conversation, surface, root, str(memory), now, now)
    log_.add_session(row)
    return row
