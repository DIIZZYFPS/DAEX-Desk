"""Workers: other agents in sessions of their own, started by the user or by Icarus.

What is said between them goes through the project's channel (ADR-0002, section 4): short
team.message events on the stream `project:<folder>`, logged apart from the sessions, whose own
logs hold everything. Icarus asks for things here through his worker process (portal.request),
and is told when an agent he gave work to is done or cannot go on: the reports wait until he is
free, and reach him together, as a turn of his own (team.report).

A chain of work that nobody asked for must end: each round from the user's question to a report
to more work is counted (`depth`), and past `workers.chain` he can only report to the user.
"""

import asyncio
import logging
from pathlib import Path

import agents
import daexconfig
import events
import worktree

from .log import title_of
from .sessions import Connection, Session, new_row, resolve_project

log = logging.getLogger("portal")
MESSAGE_CHARS = 800  # of a message on the channel (ADR-0002); the whole reply is in the session
REF = "icarus:"  # marks a worker's turn that Icarus asked for, with its depth


class Refused(Exception):
    """Why something was not done, as a sentence for whoever asked."""


def sentence(exc) -> str:
    text = str(exc).strip()
    return text[:1].upper() + text[1:] + ("" if text.endswith((".", "!", "?")) else ".")


def name_of(row) -> str:
    """What a worker is called between agents: its copy's name, such as antigravity-1a2b3c4d."""
    return Path(row.worktree).name or row.id


class Team:
    def __init__(self, portal):
        self.portal = portal
        self.starting = 0  # workers being started, which count against the limit already

    # ---- the channel ----
    def post(self, root: str, kind: str, sender: dict, to: dict, text: str, **more) -> None:
        if len(text) > MESSAGE_CHARS:
            text = text[:MESSAGE_CHARS - 1] + "…"
        self.portal.log.append({
            "v": events.V, "id": 0, "ts": events.now(), "stream": f"project:{root}",
            "scope": {"conversation": "none", "visibility": "private"}, "actor": events.SYSTEM,
            "type": events.TEAM_MESSAGE, "data": {"kind": kind, "from": sender, "to": to, "text": text, **more}})

    @staticmethod
    def _who(session: Session) -> dict:
        row = session.row
        return {"name": name_of(row) if row.agent else "icarus", "session": row.id}

    USER = {"name": "user", "session": None}

    # ---- starting one ----
    def room(self) -> None:
        most = agents.limit()
        at_work = self.starting + sum(1 for s in self.portal.sessions.values() if s.row.agent and s.pending)
        if most and at_work >= most:
            raise Refused(f"{most} agents are at work already, the most workers.max allows. Wait for one, or "
                          "the user can raise it: daex config set workers.max N (0: no limit).")

    async def start(self, session: Session, agent, task, root: str, mode: str, by: str,
                    depth: int | None = None) -> tuple[Session, str]:
        """A worker on `task`, and what to say of it. `depth`: Icarus asked, that many rounds from the user."""
        portal, cfg = self.portal, daexconfig.load()
        specs, task = agents.load(cfg), str(task or "").strip()
        spec = agents.find(agent, specs)
        if spec is None:
            raise Refused(f"There is no agent called {agent}. There are: {', '.join(s.name for s in specs)}.")
        if not spec.installed:
            raise Refused(f"{spec.title} is not installed here ({spec.command[0]})." + (f" {spec.install}" if spec.install else ""))
        if not task:
            raise Refused(f"{spec.title} needs a task.")
        if not root:
            raise Refused("No project is open: open the one it should work on first (/project).")
        self.room()
        copy = worker = None
        self.starting += 1
        try:
            copy = await asyncio.to_thread(worktree.create, Path(root), f"{spec.name}-{events.new_id('w')[2:]}",
                                           int(cfg["workers"].get("copyMB") or 0))
            row = new_row(portal.log, "worker", root, adopt=False, title=title_of(task), mode=mode, agent=spec.name,
                          parent=session.row.parent if session.row.agent else session.row.id, role="worker",
                          worktree=str(copy.path), branch=copy.branch)
            worker = portal.sessions[row.id] = Session(row, portal.settings(), {}, portal.log, self)
            await worker.start()
            worker.ask(task, None if depth is None else f"{REF}{depth}")
        except (worktree.WorktreeError, RuntimeError, OSError) as exc:
            if worker:
                await portal.delete_session(worker.row.id)
            elif copy:
                await asyncio.to_thread(worktree.remove, Path(root), copy.path, copy.branch)
            log.info("%s was not started: %s", spec.name, exc)
            raise Refused(sentence(exc)) from exc
        finally:
            self.starting -= 1
        log.info("%s: %s started %s", row.id, by, spec.name)
        self.post(root, "handoff", self.USER if depth is None else self._who(session), self._who(worker), task)
        missing = (f"\nIts copy is your last commit: {copy.uncommitted} uncommitted change(s) are not in it."
                   if copy.uncommitted else
                   "\nThe folder is not under git (or has no commit), so it works in a plain copy." if copy.plain else "")
        session.say(events.WORKER_STATUS, session=row.id, agent=spec.name, state="working", task=task,
                    branch=copy.branch, text=f"{spec.title} is on it: {row.title}{missing}")
        return worker, missing.strip()

    async def land(self, worker: Session) -> tuple[bool, str]:
        row = worker.row
        if worker.pending:
            return False, "It is still working: land it when it is done."
        try:
            landed, text = await asyncio.to_thread(worktree.land, Path(row.root), Path(row.worktree), row.branch, row.agent)
        except worktree.WorktreeError as exc:
            landed, text = False, f"Not landed: {exc}."
        worker.say(events.WORKER_STATUS, session=row.id, agent=row.agent, state="landed" if landed else "failed", text=text)
        return landed, text

    # ---- what a client asks ----
    async def client_start(self, session: Session, connection: Connection, data: dict) -> None:
        try:
            root = resolve_project(data["project"], connection.who == "local") if data.get("project") else session.row.root
            mode = data.get("mode") if data.get("mode") in ("read", "ask", "auto") else session.row.mode
            await self.start(session, data.get("agent"), data.get("task"), root, mode, connection.who)
        except (Refused, ValueError) as exc:
            self._tell(session, connection, str(data.get("agent") or ""), None, sentence(exc))

    async def client_land(self, session: Session, connection: Connection) -> None:
        row = session.row
        if not row.agent:
            return self._tell(session, connection, "", row.id, "This is not an agent's session: there is nothing to land.")
        if session.pending:
            return self._tell(session, connection, row.agent, row.id, (await self.land(session))[1])
        await self.land(session)

    @staticmethod
    def _tell(session: Session, connection: Connection, agent: str, about: str | None, text: str) -> None:
        connection.put({"v": events.V, "id": 0, "ts": events.now(), "stream": session.stream,
                        "scope": {"conversation": "none", "visibility": "private"}, "actor": events.SYSTEM,
                        "type": events.WORKER_STATUS,
                        "data": {"session": about, "agent": agent, "state": "failed", "text": text}})

    # ---- what Icarus asks, from a tool (agent_stdio.py) ----
    async def request(self, session: Session, data: dict) -> None:
        try:
            text = await self._do(session, str(data.get("action")), data)
        except Refused as exc:
            text = f"Not done: {exc}"
        except Exception as exc:  # he must get an answer, or the turn waits for nothing
            log.exception("a request from %s failed", session.row.id)
            text = f"Error: {exc}"
        session.reply(data.get("id"), text)

    async def _do(self, session: Session, action: str, data: dict) -> str:
        if action == "list":
            return self.describe(session, data.get("worker"))
        depth = session.depths.get(data.get("turn"), 0) + 1
        if action in ("start", "tell"):
            most = int((daexconfig.load().get("workers") or {}).get("chain") or 0)
            if most and depth > most:
                raise Refused(f"{most} rounds of work have passed since the user last said something. Tell them where "
                              "it stands and what you would do next, and let them say whether to go on.")
        if action == "start":
            worker, note = await self.start(session, data.get("agent"), data.get("task"), session.row.root,
                                            session.row.mode, "icarus", depth)
            return (f"Started {name_of(worker.row)}. You will be told when it is done, so do not wait for it or check "
                    "on it: say that it is on it, and end your turn." + (f" ({note})" if note else ""))
        worker = self.find(session, data.get("worker"))
        name = name_of(worker.row)
        if action == "tell":
            text = str(data.get("text") or "").strip()
            if not text:
                raise Refused("there is nothing to tell it.")
            if not worker.pending:
                self.room()
            queued = bool(worker.pending)
            await worker.start()
            worker.ask(text, f"{REF}{depth}")
            self.post(worker.row.root, "ask", self._who(session), self._who(worker), text)
            return f"{name} {'gets it after what it is doing' if queued else 'is on it'}. You will be told when it is done."
        if action == "stop":
            if not worker.pending:
                return f"{name} is not working."
            worker.reports.clear()  # he knows
            worker.stop_turn()
            return f"{name} is told to stop. What it had changed is still in its copy."
        if action == "land":
            return (await self.land(worker))[1]
        raise Refused(f"{action} is not something the Portal does.")

    def workers(self, session: Session) -> list[Session]:
        """Those started from this session, the latest first. One from before the Portal's start has no Session yet."""
        out = []
        for row in self.portal.log.sessions():
            if row.agent and row.parent == session.row.id:
                if row.id not in self.portal.sessions:
                    self.portal.sessions[row.id] = Session(row, self.portal.settings(), {}, self.portal.log, self)
                out.append(self.portal.sessions[row.id])
        return out

    def find(self, session: Session, wanted) -> Session:
        mine, wanted = self.workers(session), str(wanted or "").strip().lower()
        found = [w for w in mine if name_of(w.row).lower() == wanted] or [w for w in mine if wanted and wanted in name_of(w.row).lower()]
        if len(found) == 1:
            return found[0]
        names = ", ".join(name_of(w.row) for w in mine) or "none"
        raise Refused(f"{'several workers match' if found else 'no worker is called'} {wanted or 'that'}. Yours: {names}.")

    def describe(self, session: Session, wanted=None) -> str:
        """Where they stand; of one, its whole last reply."""
        chosen = [self.find(session, wanted)] if wanted else self.workers(session)[:20]
        lines = []
        for w in chosen:
            name = name_of(w.row)
            waits = next((e["data"]["summary"] for e in self.portal.log.pending_approvals(w.row.id)), "")
            last = self.portal.log.latest(w.stream, (events.MESSAGE_FINAL, events.ERROR))
            said = str((last or {}).get("data", {}).get("text") or (last or {}).get("data", {}).get("message") or "")
            state = (f"waits for the user to approve: {waits}" if waits else f"working: {w.doing or 'thinking'}" if w.pending
                     else "has not answered yet" if not last else "done" if last["type"] == events.MESSAGE_FINAL else "did not finish")
            lines.append(f"{name} ({w.row.title}): {state}")
            if wanted and said:
                lines.append(f"Its last reply:\n{said}")
            elif said and not w.pending:
                lines.append(f"  {title_of(said)}")
            if not w.pending:  # told now: the report would say it again
                session.inbox = [m for m in session.inbox if m["name"] != name]
        return "\n".join(lines) or "No worker has been started from this conversation."

    # ---- when a turn ends ----
    def ended(self, session: Session, event: dict) -> None:
        """A session's turn is over: a worker's is reported; Icarus may be free for reports."""
        if not session.row.agent:
            session.depths.pop(event["data"].get("turn"), None)
            return
        data, row = event["data"], session.row
        depth = session.reports.pop(data.get("turn"), None)
        finished = event["type"] == events.MESSAGE_FINAL and bool(data.get("done"))
        text, kind = str(data.get("text") or data.get("message") or ""), "done" if finished else "blocked"
        changes = {"changes": data["changes"]} if data.get("changes") else {}
        parent = self.portal.sessions.get(row.parent)
        self.post(row.root, kind, self._who(session),
                  self.USER if depth is None or parent is None else self._who(parent), text, **changes)
        if depth is None or parent is None or parent.deleted:
            return  # the user gave it this one, and follows it
        spec = agents.find(row.agent)
        parent.inbox.append({"name": name_of(row), "title": spec.title if spec else row.agent, "session": row.id, "kind": kind,
                             "text": text if len(text) <= MESSAGE_CHARS else
                             text[:MESSAGE_CHARS] + f"… (cut: workers with worker {name_of(row)} gives all of it)",
                             "depth": depth, **changes})
        self.portal._later(self.deliver(parent))

    async def deliver(self, session: Session) -> None:
        """Give Icarus the reports that wait, all at once, if he is not answering something."""
        if not session.inbox or session.pending or session.delivering or session.deleted:
            return
        session.delivering = True
        try:
            await session.start()  # he may be resting
        except RuntimeError:
            session.delivering = False
            raise
        messages, session.inbox = session.inbox, []
        if not messages:
            session.delivering = False
            return
        session.report_depth = max(m.pop("depth") for m in messages)
        session.deliver(messages)
