"""A session: one agent worker process and the connections following it (ADR-0003, section 2).

The worker is agent_stdio.py (Icarus, and DAEX's own worker) or acp_worker.py (the other agents), speaking
the event protocol on its stdin and stdout. It keeps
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
from pathlib import Path

import agents
import budget
import daexconfig
import events
import projects

from . import places
from .config import REPO, Settings, approvals_file, state_dir
from .log import Log, SessionRow, title_of

log = logging.getLogger("portal")
READY_WITHIN = 30  # seconds for Icarus to start; another agent may first sign in or update itself
AGENT_READY_WITHIN = 120
BUDGET = "budget"  # the tool named in the Portal's own question, whether agents may go on (team.py)
LEGACY_MEMORY = "agent-memory.json"  # the TUI's conversation file before the Portal


@dataclass
class Connection:
    id: str
    who: str
    may: set[str]
    surface: str
    channel: str = ""  # the project whose channel it follows too (team.open)
    place: str = ""  # where on a chat platform it speaks for (places.py)
    access: "places.Access | None" = None  # what that place got when it connected
    closing: str = ""  # why the Portal closes it, once what is queued has been sent
    outbox: "asyncio.Queue[dict | None]" = field(default_factory=asyncio.Queue)

    def put(self, event: "dict | None") -> None:
        # ADR-0003 section 10. A gated place only ever follows its own session; this holds even if
        # something else is sent its way.
        if event and self.access and self.access.gated and event["scope"]["visibility"] != "public" \
                and event["type"] not in (events.HELLO, events.ERROR):
            return
        self.outbox.put_nowait(event)


class Session:
    def __init__(self, row: SessionRow, settings: Settings, caps: dict, log_: Log, team=None):
        self.row = row
        self.settings = settings
        self.caps = caps  # chosen once, by the hello that started it: picks the prompt fragment
        self.log = log_
        self.stream = f"session:{row.id}"
        self.connections: dict[str, Connection] = {}
        self.pending: set[int] = set()  # turns taken and not yet ended
        self.gate = places.gate(daexconfig.load(), row.place) if row.place else None  # the rules it runs under
        self.info: dict = {}  # the worker's own hello
        self.doing = ""  # the latest step of the running turn, for the list of sessions
        self.deleted = False  # nothing is logged or started for it any more
        self._proc: asyncio.subprocess.Process | None = None
        self._ready: asyncio.Future | None = None
        self._lock = asyncio.Lock()
        self.stale = False  # the settings changed during a turn: restart once it is over
        self.idle_since: float | None = None  # nobody follows it and nothing is running (Portal.rest_idle)
        self.team = team  # team.Team: what Icarus asks for, and what becomes of a turn
        self.inbox: list[dict] = []  # reports from workers, until Icarus is free
        self.delivering = False  # some are on their way to him
        self.report_depth = 0  # theirs, until their turn has a number
        self.depths: dict[int, int] = {}  # his turns that reports began: rounds since the user's question
        self.reports: dict[int, int] = {}  # a worker's turns that he asked for, likewise
        self.questions: dict[int, object] = {}  # a worker's turns that another's question began (team.Ask)
        self.letters: list[dict] = []  # what other agents left for this worker, until it next reads
        self.from_team: dict[int, str] = {}  # his turns that the user asked for on a project's channel
        self.owed: int | None = None  # a lead's: Icarus waits for the outcome, that many rounds from the user
        self.due = 0  # tasks that he, or its lead, gave this worker and has not heard of
        self.since: float | None = None  # it has been at work, with nobody to wait for, from then on
        self.blocked: set[str] = set()  # its requests that wait for the user
        self.last_turn = 0  # turns go on being numbered from here when the worker restarts

    # ---- the worker ----
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        async with self._lock:
            if self.running or self.deleted:
                return
            import subprocess
            no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
            self._proc = await asyncio.create_subprocess_exec(
                sys.executable, "-u", *self._command(),
                "--session", self.row.id, "--conversation", self.row.conversation,
                "--approvals", str(approvals_file()), "--mode", self.row.mode,
                "--grants", ",".join(self.team.allowed(self)) if self.team else "",
                "--turns-from", str(self.last_turn),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, **no_window,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"},
                limit=2**20,
            )
            self._ready = asyncio.get_running_loop().create_future()
            asyncio.create_task(self._read(self._proc))
            asyncio.create_task(self._drain(self._proc))
            self._write({"type": events.HELLO, "data": {"surface": self.row.surface, "caps": self.caps}})
            within = AGENT_READY_WITHIN if self.row.agent else READY_WITHIN
            try:
                await asyncio.wait_for(asyncio.shield(self._ready), timeout=within)
            except asyncio.TimeoutError:
                raise RuntimeError(f"the agent did not start within {within} seconds") from None

    @property
    def lead(self) -> bool:
        return self.row.role == "lead"

    @property
    def builtin(self) -> bool:
        """DAEX's own worker, or a lead: the same program as Icarus, on the config's models."""
        if self.lead:
            return True
        spec = agents.find(self.row.agent) if self.row.agent else None
        return bool(spec and spec.builtin)

    def _command(self) -> list[str]:
        row, s = self.row, self.settings
        if row.place:  # nothing of the user's: no team, no projects but the one it was given, a store of its own
            self.gate = places.gate(daexconfig.load(), row.place)
            root = places.root(self.gate)
            if root != row.root:
                row.root = root
                self.log.set_root(row.id, root)
            return [str(REPO / "agent_stdio.py"), "--public", *(["--root", root] if root else []), *(["--web"] if self.gate.web else []),
                    "--budget", str(s.budget), "--max-turns", str(s.max_turns), "--memory", row.memory,
                    "--store", str(places.store(row.place, self.gate)), "--hands", "read"]
        if self.lead:
            return [str(REPO / "agent_stdio.py"), "--lead", row.name, "--root", row.root, "--memory", row.memory, "--team", *self._talk(),
                    "--budget", str(s.lead_budget), "--max-turns", str(s.worker_turns), "--store", str(state_dir() / "memory.db")]
        if self.builtin:
            return [str(REPO / "agent_stdio.py"), "--agent", row.agent, "--root", row.worktree,
                    "--project", row.root, "--branch", row.branch, "--memory", row.memory,
                    *self._talk(), "--budget", str(s.worker_budget), "--max-turns", str(s.worker_turns),
                    "--store", str(state_dir() / "memory.db"), "--hands", ",".join(s.hands)]
        if row.agent:
            return [str(REPO / "acp_worker.py"), "--agent", row.agent, "--cwd", row.worktree,
                    "--project", row.root, "--branch", row.branch, "--state", row.memory, *self._talk()]
        return [str(REPO / "agent_stdio.py"),
                *(["--root", row.root] if row.root else []),  # none: no project open
                # The models, their keys and the embedder come from the config, read by the agent.
                "--budget", str(s.budget), "--max-turns", str(s.max_turns), "--memory", row.memory,
                "--store", str(state_dir() / "memory.db"), "--hands", ",".join(s.hands), "--team"]

    @staticmethod
    def _talk() -> list[str]:
        return ["--talk"] if (daexconfig.load().get("workers") or {}).get("talk", True) else []

    def ask(self, text: str, ref: str | None = None, about: str = "") -> None:
        """A question from the Portal itself: a worker's task."""
        self._write({"type": events.MESSAGE_USER, "data": {"text": text, "ref": ref, **({"about": about} if about else {}), **self._notes()}})

    def _notes(self) -> dict:
        """What other agents left for this one goes along with the next thing it is told."""
        notes = [m for m in self.letters if "late" not in m]
        self.letters = [m for m in self.letters if "late" in m]
        return {"notes": notes} if notes else {}

    @property
    def wakes(self) -> bool:
        """Something waits that he is to answer: a note does not need him to."""
        return any(m["kind"] != "note" for m in self.inbox)

    def stop_turn(self) -> None:
        self._write({"type": events.TURN_CONTROL, "data": {"action": "stop"}})

    def reply(self, request_id, text: str) -> None:
        self._write({"type": events.PORTAL_REPLY, "data": {"id": request_id, "text": text}})

    def grant(self, kinds: list[str], by: str, connection: str | None) -> None:
        self._write({"type": events.GRANTS_SET, "data": {"kinds": kinds, "by": by, "connection": connection}})

    def deliver(self, messages: list[dict]) -> None:
        self._write({"type": events.TEAM_DELIVER, "data": {"messages": messages}})

    def say(self, kind: str, **data) -> None:
        """An event of the Portal's own, on this session's record."""
        self.publish({"v": events.V, "id": 0, "ts": events.now(), "stream": self.stream,
                      "actor": events.SYSTEM, "type": kind, "data": data})

    async def restart(self, settings: Settings) -> None:
        """New settings take effect for the next turn; a turn being answered is not cut short:
        the worker is restarted when the last one ends (see publish)."""
        self.settings = settings
        if not self.running or (self.row.agent and not self.builtin):  # another agent has settings of its own
            return
        if self.pending or self.delivering:
            self.stale = True
            return
        self.stale = False
        await self.stop()
        await self.start()

    @property
    def idle(self) -> bool:
        return not self.connections and not self.pending and not self.wakes and not self.delivering

    async def rest(self) -> None:
        """End the worker of a session nobody follows. The session stays, and the next client
        or question starts it again where it was."""
        async with self._lock:  # a start waits for this one to be gone
            proc = self._proc
            if not self.idle or proc is None or proc.returncode is not None:
                return
            self._proc = None  # not running from here on: nothing more is written to it
            await _end(proc)

    async def delete(self) -> None:
        """For good: whoever follows it is let go, and what it is doing is stopped."""
        if self.team:
            self.team.gone(self)
        self.deleted = True
        for connection in list(self.connections.values()):
            connection.closing = "no session"
            connection.put(None)
        async with self._lock:
            if self.running:
                if self.pending:
                    self._write({"type": events.TURN_CONTROL, "data": {"action": "stop"}})
                await _end(self._proc)

    async def stop(self) -> None:
        proc = self._proc
        if proc and proc.returncode is None:
            await _end(proc)

    def _write(self, event: dict) -> None:
        if self.running:
            self._proc.stdin.write((json.dumps({"v": events.V, **event}) + "\n").encode())

    async def _drain(self, proc) -> None:
        async for line in proc.stderr:
            log.debug("%s worker: %s", self.row.id, line.decode(errors="replace").rstrip())

    async def _read(self, proc) -> None:
        ready = self._ready  # this worker's own: another may have started by the time it ends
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
            if event.get("type") == events.PORTAL_REQUEST:  # between him and the Portal: no client sees it
                if self.team:
                    asyncio.get_running_loop().create_task(self.team.request(self, data))
                continue
            if event.get("type") == events.WORKER_USAGE:  # likewise
                self.spend(**{k: float(data.get(k) or 0) for k in ("tokens", "cost")})
                continue
            if event.get("type") == events.ERROR and data.get("code") == "fatal":
                if self._ready and not self._ready.done():
                    self._ready.set_exception(RuntimeError(data.get("message", "the agent failed")))
                continue
            self.publish(event)
        # The worker is gone. Turns it was answering will get no answer: say so.
        code = await proc.wait()
        log.info("%s worker exited with %s", self.row.id, code)
        if ready and not ready.done():
            ready.set_exception(RuntimeError(f"the agent exited with {code}"))
        if self._proc is not None and self._proc is not proc:
            return  # what is pending now is the next worker's
        self.delivering = False
        for turn in sorted(self.pending):
            self.publish(_error(self, turn, "internal", "the agent stopped while answering"))
        for request in self.log.pending_approvals(self.row.id):  # nobody can act on them now
            if request["data"]["tool"] == BUDGET:  # the Portal's own question
                continue
            self.publish({"v": events.V, "id": 0, "ts": events.now(), "stream": self.stream,
                          "actor": events.SYSTEM, "type": events.APPROVAL_DECISION,
                          "data": {"id": request["data"]["id"], "turn": request["data"]["turn"],
                                   "decision": "cancelled", "by": "core", "connection": None,
                                   "always": False}})

    # ---- events out ----
    def publish(self, event: dict) -> None:
        """Log an event from the worker under this session's stream, then send it to all."""
        if self.deleted:
            return
        data = event.get("data", {})
        kind = event.get("type")
        if kind == events.STATUS and data.get("kind") != "context":
            self.doing = str(data.get("text") or "")
        if kind in (events.MESSAGE_USER, events.TEAM_REPORT):
            self.pending.add(data.get("turn"))
            self.clock()
            if isinstance(data.get("turn"), int):
                self.last_turn = max(self.last_turn, data["turn"])
        if kind == events.TEAM_REPORT:
            self.delivering = False
            self.depths[data["turn"]] = self.report_depth
        if kind == events.MESSAGE_USER:
            ref = data.get("ref")  # only the Portal asks without a connection
            if data.get("connection") is None and isinstance(ref, str) and ref.startswith("icarus:"):
                self.reports[data["turn"]] = int(ref.removeprefix("icarus:"))
            elif data.get("connection") is None and self.team and isinstance(ref, str) and ref.startswith("peer:"):
                if ref.removeprefix("peer:") in self.team.asks:
                    self.questions[data["turn"]] = self.team.asks[ref.removeprefix("peer:")]
            elif data.get("connection") is None and ref == "team":
                self.from_team[data["turn"]] = self.row.root
            if not self.row.title:
                self.row.title = title_of(data.get("text", ""))
                self.log.set_title(self.row.id, self.row.title)
        elif kind in (events.MESSAGE_FINAL, events.ERROR) and data.get("turn") is not None:
            if data["turn"] in self.pending and self.row.agent:
                self.spend(turns=1)
            self.pending.discard(data.get("turn"))
            self.doing = ""
            self.clock()
            if not self.pending:
                asyncio.get_running_loop().create_task(self._free())
        if kind == events.ERROR and data.get("turn") is None:
            # Not part of any turn (a line the worker refused): for the moment, not the record.
            return self.broadcast({**self._envelope(event), "id": 0})
        if kind == events.SESSION_RESET:
            self.row.conversation = data.get("conversation", self.row.conversation)
            if not self.row.place:  # that one is called after its channel
                self.row.title = ""
                self.log.set_title(self.row.id, "")
        if kind == events.SESSION_MODE:  # a worker started again goes on in it
            self.row.mode = data["mode"]
            self.log.set_mode(self.row.id, self.row.mode)
        if kind == events.SESSION_PROJECT:  # a worker started again opens it at once
            self.row.root = data.get("root") or ""
            self.log.set_root(self.row.id, self.row.root)
        self.log.touch(self.row.id, self.row.conversation)
        logged = self.log.append(self._envelope(event))
        if kind == events.APPROVAL_REQUEST:
            self.log.add_approval(self.row.id, logged)
            self.blocked.add(data["id"])
            self.clock()
        elif kind == events.APPROVAL_DECISION:
            self.log.decide_approval(data)
            self.blocked.discard(data["id"])
            self.clock()
        self.broadcast(logged)
        if self.team and self.row.agent and kind in (events.APPROVAL_REQUEST, events.APPROVAL_DECISION):
            self.team.approval(self, logged)
        if self.team and kind == events.APPROVAL_DECISION and data.get("granted"):
            self.team.grant(self, data)
        if self.team and kind in (events.MESSAGE_FINAL, events.ERROR):
            self.team.ended(self, logged)

    # ---- what it uses ----
    def clock(self) -> None:
        """Count the time up to now, and go on counting if it is at work and not waiting for the user."""
        if self.since is not None and self.row.agent:
            self.spend(seconds=time.monotonic() - self.since)
        self.since = time.monotonic() if self.pending and not self.blocked else None

    @property
    def spent(self) -> dict:
        try:
            return json.loads(self.row.spent) if self.row.spent else {}
        except ValueError:
            return {}

    def spend(self, **used: float) -> None:
        self.row.spent = json.dumps(budget.add(self.spent, used))
        self.log.set_spending(self.row)

    async def _free(self) -> None:
        """No question is left: changed settings take hold, then reports that waited are read."""
        if self.stale and not self.pending:
            await self.restart(self.settings)
        if self.team:
            await self.team.deliver(self)

    def _envelope(self, event: dict) -> dict:
        return {**event, "stream": self.stream,
                "scope": {"conversation": self.row.conversation, "visibility": "public" if self.row.place else "private"}}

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
        waiting = self.log.pending_approvals(self.row.id)
        for event in waiting:
            if since is None or event["id"] <= since:
                connection.put(event)
        if since is not None:
            replay = self.log.since(self.stream, since)
            # A request the Portal stopped under never got its decision event: sent again, it
            # would look as if it still waited.
            live = {e["data"]["id"] for e in waiting} | {
                e["data"].get("id") for e in replay if e["type"] == events.APPROVAL_DECISION}
            for event in replay:
                if event["type"] != events.APPROVAL_REQUEST or event["data"]["id"] in live:
                    connection.put(event)
        for event in self.team.waiting_under(self) if self.team else ():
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
        data.pop("notes", None)  # only the Portal adds those
        data.pop("about", None)
        if event["type"] == events.MESSAGE_USER:
            data["connection"] = connection.id
            data.update(self._notes())
        if event["type"] in (events.APPROVAL_DECISION, events.MODE_SET):  # the audit trail: who answered, from where
            data["by"], data["connection"] = connection.who, connection.id
        if event["type"] == events.PROJECT_OPEN:
            data = {"project": resolve_project(data.get("project"), connection.who == "local"),
                    "by": connection.who}
        if not self.running:
            await self.start()
        self._write({"type": event["type"], "data": data})


async def _end(proc) -> None:
    """Its stdin closes, so it leaves by itself; killed if it does not."""
    proc.stdin.close()
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except asyncio.TimeoutError:
        proc.kill()


def resolve_project(wanted, local: bool) -> str | None:
    """The folder a project.open names: a listed project by name (or folder); None for none.
    This machine may also name any folder, which then joins the list."""
    if wanted in (None, "", "none"):
        return None
    wanted = str(wanted)
    found = projects.find(wanted)
    if found:
        return found.root
    if local and ("/" in wanted or wanted.startswith("~") or Path(wanted).is_absolute()):
        return projects.add(wanted).root  # raises ValueError if it is not a folder
    names = ", ".join(p.name for p in projects.load()) or "none yet"
    raise ValueError(f"no project called {wanted} (projects: {names})")


def _error(session: Session, turn, code: str, message: str) -> dict:
    return {"v": events.V, "id": 0, "ts": events.now(), "stream": session.stream,
            "actor": events.SYSTEM, "type": events.ERROR,
            "data": {"turn": turn, "code": code, "message": message}}


def new_row(log_: Log, surface: str, root: str, adopt: bool = True, **more) -> SessionRow:
    """A new session for this folder and surface kind, continuing the TUI's pre-Portal
    conversation if there is one for this folder (unless not to `adopt` it)."""
    session_id, conversation = events.new_id("s"), events.new_id("c")
    memory = state_dir() / "sessions" / f"{session_id}.json"
    memory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    legacy = state_dir() / LEGACY_MEMORY
    if adopt and surface == "text" and legacy.exists():
        try:
            if json.loads(legacy.read_text()).get("root") == root:
                shutil.copyfile(legacy, memory)
                memory.chmod(0o600)
                legacy.rename(legacy.with_suffix(".json.before-portal"))
        except (OSError, ValueError):
            pass
    now = time.time()
    row = SessionRow(session_id, conversation, surface, root, str(memory), now, now, **more)
    log_.add_session(row)
    return row
