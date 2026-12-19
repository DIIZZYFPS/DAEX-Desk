"""Workers: other agents in sessions of their own, started by the user or by Icarus.

What is said between them goes through the project's channel (ADR-0002, section 4): short
team.message events on the stream `project:<folder>`, logged apart from the sessions, whose own
logs hold everything. Icarus asks for things here through his worker process (portal.request),
and is told when an agent he gave work to is done or cannot go on: the reports wait until he is
free, and reach him together, as a turn of his own (team.report).

A chain of work that nobody asked for must end: each round from the user's question to a report
to more work is counted (`depth`), and past `workers.chain` he can only report to the user.

Agents started from one chat may also ask each other, and Icarus, things (`_send`): each message
names one of them, a question holds its asker until the answer or workers.wait, and a note wakes
nobody. Those count towards the same chain, and workers.messages is how many they may send before
it waits for the user. Nothing here lets an agent approve anything, or hand out work.

Except a lead (ADR-0002, section 1): Icarus, or the user, gives it a whole feature; it splits that up
and hands the parts to workers of its own, who report to it as his do to him. When nothing of it is
left to do, he is told the outcome. So sessions are a tree: a chat, its leads and workers, and
under a lead its workers. What it learns is kept with the project (leads.py).

What all of them use counts against the chat's budget (budget.py). Once that is used up, nothing new is
handed out until the user, who is asked on a card, lets them go on; what runs already is not cut off.
"""

import asyncio
import json
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import agents
import budget
import daexconfig
import events
import gate
import leads
import worktree

from .log import title_of
from .sessions import BUDGET, Connection, Session, new_row, resolve_project

log = logging.getLogger("portal")
MESSAGE_CHARS = 800  # of a message on the channel (ADR-0002); the whole reply is in the session
REF = "icarus:"  # marks a worker's turn that Icarus asked for, with its depth
PEER = "peer:"  # and one that another worker's question began, with the question's id
FROM_TEAM = "team"  # marks a question to Icarus that the user wrote on the channel
WINDOW = 600.0  # seconds over which workers.messages counts (ADR-0002, section 6)
REPLAY = 200  # messages of the channel shown to who opens it
QUESTION = """{text}

[A question from {name}, another agent on this project, not from the user. Answer it in a few sentences, \
from what you know or can look up. It is not a task: change nothing for it.]"""
GO_ON = "[The user lets the agents go on: they may use {more} more. Take up again what was held back for that.]"
ASK_AGAIN = 7 * 86_400  # seconds the question about a budget stays open
COUNT_EVERY = 5.0  # seconds between looks at the time used by what is running
LATE = """{text}

[That is {name}'s answer to what you asked it earlier ({asked}). Go on from where you were.]"""


class Refused(Exception):
    """Why something was not done, as a sentence for whoever asked."""


def sentence(exc) -> str:
    text = str(exc).strip()
    return text[:1].upper() + text[1:] + ("" if text.endswith((".", "!", "?")) else ".")


def name_of(row) -> str:
    """What a worker is called between agents: its copy's name, such as antigravity-1a2b3c4d. A lead has its own."""
    return row.name or Path(row.worktree).name or row.id


def title(row) -> str:
    if row.role == "lead":
        return f"{row.name} (lead)"
    spec = agents.find(row.agent)
    return spec.title if spec else row.agent


@dataclass
class Ask:
    """A question between agents that has no answer yet."""
    id: str
    asker: Session
    of: Session
    text: str
    depth: int
    report: int | None  # the asker's turn was one Icarus waits for, that many rounds from the user
    answer: asyncio.Future
    waiting: bool = True  # the asker still waits; if not, a late answer reaches it as a turn
    dropped: bool = False  # the asker was stopped: the answer is only kept


class Team:
    def __init__(self, portal):
        self.portal = portal
        self.starting = 0  # workers being started, which count against the limit already
        self.asks: dict[str, Ask] = {}
        self.sent: dict[str, deque] = defaultdict(deque)  # per chat: (when, what) its agents said to each other
        self.paused: set[str] = set()  # the chats whose user was told that it was too much
        self.cards: dict[str, dict] = {}  # per chat, the question whether its agents may go on: its id, until when
        self.warned: set[str] = set()  # the chats whose user was told that the budget is nearly used
        self.enough: set[str] = set()  # those whose user said no to that
        self.held: dict[str, dict[str, int | None]] = defaultdict(dict)  # per chat, who was refused: with the depth

    # ---- the tree ----
    def top(self, session: Session) -> Session:
        """The chat a session belongs to: itself, if nothing above it is left."""
        seen = {session.row.id}
        while session.row.parent and session.row.parent not in seen and (above := self._session(session.row.parent)):
            seen.add(above.row.id)
            session = above
        return session

    def under(self, session: Session) -> list[Session]:
        """Every agent under it: its leads and workers, and theirs."""
        out, rows = [], self.portal.log.sessions()
        todo = [session.row.id]
        while todo:
            at = todo.pop(0)
            for row in rows:
                if row.agent and row.parent == at and row.id != session.row.id and all(row.id != s.row.id for s in out):
                    out.append(self._session(row.id))
                    todo.append(row.id)
        return out

    def _above(self, session: Session) -> list[Session]:
        """Those it was started from that are loaded, the nearest first."""
        out = []
        while (session := self.portal.sessions.get(session.row.parent)) and session not in out:
            out.append(session)
        return out

    def leaves(self, row) -> None:
        """A session is deleted: who worked for a lead belongs to the chat now, which also keeps the count of what was used."""
        parent = self._session(row.parent) if row.parent else None
        if parent is None:
            for of in (self.cards, self.held):
                of.pop(row.id, None)
            return
        self.top(parent).spend(**json.loads(row.spent or "{}"))
        for r in self.portal.log.sessions():
            if r.agent and r.parent == row.id:
                self._session(r.id).row.parent = row.parent
                self.portal.log.set_parent(r.id, row.parent)

    # ---- the channel ----
    def post(self, root: str, kind: str, sender: dict, to: dict, text: str, **more) -> None:
        if len(text) > MESSAGE_CHARS:
            text = text[:MESSAGE_CHARS - 1] + "…"
        logged = self.portal.log.append({
            "v": events.V, "id": 0, "ts": events.now(), "stream": f"project:{root}",
            "scope": {"conversation": "none", "visibility": "private"}, "actor": events.SYSTEM,
            "type": events.TEAM_MESSAGE, "data": {"kind": kind, "from": sender, "to": to, "text": text, **more}})
        for session in self.portal.sessions.values():
            for connection in session.connections.values():
                if connection.channel == root:
                    connection.put(logged)

    def client_open(self, session: Session, connection: Connection, data: dict) -> None:
        """Follow the project's channel on this connection, from `since` or its latest messages."""
        root = session.row.root if data.get("open") is not False else ""
        connection.channel = root
        if not root:
            return
        stream, since = f"project:{root}", data.get("since")
        last = self.portal.log.last(stream)
        connection.put(self._notice(session, events.TEAM_CHANNEL, {"channel": stream, "root": root, "last": last}))
        for event in self.portal.log.since(stream, since if isinstance(since, int) else max(0, last - REPLAY)):
            connection.put(event)

    async def client_say(self, session: Session, connection: Connection, data: dict) -> None:
        """The user speaks on the channel: to Icarus, in the chat this session belongs to, or to a worker."""
        to, text = str(data.get("to") or "").strip().lower(), str(data.get("text") or "").strip()
        try:
            if not text:
                raise Refused("there is nothing to say.")
            chat = self.top(session)
            self.heard(session)
            if to == "icarus":
                if chat.row.agent:
                    raise Refused("the chat it was started from is gone.")
                await chat.start()
                chat.ask(text, FROM_TEAM, "The user wrote this in the team chat, where the agents on the project are. "
                         "Those started from this conversation:\n" + self.describe(chat, peek=True))
                return self.post(session.row.root, "ask", self.USER, self._who(chat), text)
            if "approve" not in connection.may:
                raise Refused(f"{connection.who} may not direct an agent.")
            rows = [r for r in self.portal.log.sessions() if r.agent and r.root == session.row.root]
            own = [w.row for w in self.under(chat)]  # two chats may each have a lead of that name
            near = [r for r in own if name_of(r).lower() == to and r.root == session.row.root]
            worker = self._session(near[0].id if len(near) == 1 else self._named(rows, to).id)
            self.heard(worker)
            await worker.start()
            worker.ask(text)
            self.post(worker.row.root, "ask", self.USER, self._who(worker), text)
        except (Refused, RuntimeError) as exc:
            self._tell(session, connection, "", None, sentence(exc))

    def heard(self, session: Session) -> None:
        """The user said something in this chat or to one of its agents: they may go on talking."""
        chat = self.top(session).row.id
        self.sent.pop(chat, None)
        self.paused.discard(chat)
        self.enough.discard(chat)

    # ---- what they may do without asking ----
    def allowed(self, session: Session) -> list[str]:
        """The kinds of request the user allowed this session, or all the agents of its chat."""
        row = session.row
        found = {g for g in row.grants.split(",") if g and not g.startswith("team:")}
        for above in self._follows(session):
            found |= {g.removeprefix("team:") for g in above.row.grants.split(",") if g.startswith("team:")}
        return sorted(found)

    def _follows(self, session: Session) -> list[Session]:
        """The sessions above it whose mode it goes by, up to the chat or to one with a mode of its own."""
        out = []
        while session.row.agent and not session.row.own_mode and session.row.parent and (above := self._session(session.row.parent)) \
                and above not in out:
            out.append(above)
            session = above
        return out

    def _followers(self, session: Session) -> list[Session]:
        return [x for w in self.workers(session) if not w.row.own_mode for x in (w, *self._followers(w))]

    def grant(self, session: Session, data: dict) -> None:
        """An approval that covers more than the one request (gate.granted): kept, and told to whom it is for."""
        given, row = data["granted"], session.row
        ids = [k for k in given.get("ids") or [] if k in gate.KINDS]
        chat = self.top(session) if row.agent and given.get("scope") == "team" else None
        chat = None if chat is session else chat
        self._keep(session, ids if chat is None or row.own_mode else [])
        if chat:
            self._keep(chat, [f"team:{k}" for k in ids])
        for s in [session, *(self.under(chat) if chat else [])]:
            if s.running:
                s.grant(self.allowed(s), data.get("by"), data.get("connection"))

    def _keep(self, session: Session, grants: list[str]) -> None:
        session.row.grants = ",".join(sorted({g for g in session.row.grants.split(",") if g} | set(grants)))
        self.portal.log.set_allowed(session.row)

    async def set_mode(self, session: Session, connection: Connection, event: dict) -> None:
        """The agents started from a chat follow its mode, until one is given another by hand. In
        the modes that ask, what was allowed before is asked about again."""
        mode, row = event["data"].get("mode"), session.row
        if mode not in gate.MODES:
            return await session.send(connection, event)  # it is refused there
        chat = self._session(row.parent) if row.agent else None
        row.own_mode = "1" if chat and chat.row.mode != mode else ""
        follow = self._followers(session)
        for s in (session, *follow):
            s.row.mode = mode
            if mode != "auto":
                s.row.grants = ""
            self.portal.log.set_allowed(s.row)
        for s in (session, *follow):
            if s.running or s is session:
                if s.running:  # first, so that nothing is let through in between
                    s.grant(self.allowed(s), connection.who, connection.id)
                await s.send(connection, event)

    # ---- an agent that waits for the user ----
    def _asking(self, worker: Session, event: dict, parent: Session) -> dict:
        return {**event, "id": 0, "stream": parent.stream,
                "data": {**event["data"], "worker": {"session": worker.row.id, "name": name_of(worker.row),
                                                     "title": title(worker.row)}}}

    def approval(self, worker: Session, event: dict) -> None:
        """A worker asks the user, or was answered: the chat it was started from shows it too, so
        that it can be answered there. Icarus is not woken for it: he may not answer."""
        data, row = event["data"], worker.row
        for parent in self._above(worker):  # a lead's worker asks in the chat as well
            parent.broadcast(self._asking(worker, event, parent))
        if event["type"] == events.APPROVAL_REQUEST:
            self.post(row.root, "ask", self._who(worker), self.USER, f"May I {data['summary']}?" if data["tool"] != "agent_tool" else f"Waits for you: {data['summary']}", approval=data["id"])
        else:
            said = {"approved": "Yes.", "denied": "No.", "expired": "Nobody answered in time: not done."}
            self.post(row.root, "reply", self.USER, self._who(worker),
                      said.get(data["decision"], "No longer asked."), approval=data["id"])

    def waiting_under(self, session: Session) -> list[dict]:
        """What the agents started from this session wait for, for a client that joins it."""
        return [self._asking(worker, event, session) for worker in list(self.portal.sessions.values())
                if session in self._above(worker) for event in self.portal.log.pending_approvals(worker.row.id)]

    def asked_by(self, session: Session, request_id) -> Session:
        """Whose request a decision sent to `session` answers: its own, or that of an agent started from it."""
        return next((w for w in self.portal.sessions.values() if session in self._above(w)
                     and any(e["data"]["id"] == request_id for e in self.portal.log.pending_approvals(w.row.id))), session)

    def gone(self, session: Session) -> None:
        """A session is being deleted: nothing of it can be answered or waited for any more."""
        for event in self.portal.log.pending_approvals(session.row.id):
            data = {"id": event["data"]["id"], "turn": event["data"]["turn"], "decision": "cancelled", "by": "core",
                    "connection": None, "always": False}
            self.portal.log.decide_approval(data)
            if session.row.agent:
                self.approval(session, {**event, "type": events.APPROVAL_DECISION, "ts": events.now(), "data": data})
        for ask in list(self.asks.values()):
            if ask.of is session:
                self._answered(ask, "(It was deleted before it answered.)")
            elif ask.asker is session:
                self.asks.pop(ask.id, None)

    @staticmethod
    def _who(session: Session) -> dict:
        row = session.row
        return {"name": name_of(row) if row.agent else "icarus", "session": row.id}

    USER = {"name": "user", "session": None}

    # ---- starting one ----
    def room(self) -> None:
        most = agents.limit()
        held = {a.asker for a in self.asks.values() if a.waiting}  # these do nothing until they are answered
        at_work = self.starting + sum(1 for s in self.portal.sessions.values()  # a lead only thinks: it would keep its own from starting
                                      if s.row.agent and not s.lead and s.pending and s not in held)
        if most and at_work >= most:
            raise Refused(f"{most} agents are at work already, the most workers.max allows. Wait for one, or "
                          "the user can raise it: daex config set workers.max N (0: no limit).")

    async def start(self, session: Session, agent, task, root: str, mode: str, by: str,
                    depth: int | None = None, called="") -> tuple[Session, str]:
        """A worker on `task`, and what to say of it. `called`: the task in a few words, for lists; else its beginning. `depth`: Icarus asked, that many rounds from the user."""
        portal, cfg = self.portal, daexconfig.load()
        specs, task = agents.load(cfg), str(task or "").strip()
        spec = agents.find(agent, specs)
        if spec is None:
            raise Refused(f"There is no agent called {agent}. There are: {', '.join(s.name for s in specs)}.")
        if not spec.installed:
            raise Refused(f"{spec.title} {spec.missing}")
        if not task:
            raise Refused(f"{spec.title} needs a task.")
        if not root:
            raise Refused("No project is open: open the one it should work on first (/project).")
        if depth is not None:
            self.hold(session, depth)
        self.room()
        copy = worker = None
        self.starting += 1
        try:
            copy = await asyncio.to_thread(worktree.create, Path(root), f"{spec.name}-{events.new_id('w')[2:]}",
                                           int(cfg["workers"].get("copyMB") or 0))
            chat = self._session(session.row.parent) if session.row.agent and not session.lead else session
            row = new_row(portal.log, "worker", root, adopt=False, title=title_of(called or "") or title_of(task), mode=mode, agent=spec.name,
                          parent=chat.row.id if chat else session.row.parent, role="worker",
                          own_mode="1" if chat and chat.row.mode != mode else "",
                          worktree=str(copy.path), branch=copy.branch)
            worker = portal.sessions[row.id] = Session(row, portal.settings(), {}, portal.log, self)
            await worker.start()
            self._task(worker, task, depth)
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

    @staticmethod
    def _task(worker: Session, text: str, depth: int | None) -> None:
        """Something to do. `depth`: whoever is above it asked, and hears of the outcome."""
        worker.ask(text, None if depth is None else f"{REF}{depth}")
        if depth is not None:
            worker.due += 1

    async def assign(self, session: Session, name, task, root: str, mode: str, depth: int | None = None, called="") -> tuple[Session, bool]:
        """A whole feature for a lead: the one of that name in this chat, or a new one, which starts
        with what the last of that name wrote down. Returns it, and whether it was there."""
        portal, cfg, task = self.portal, daexconfig.load(), str(task or "").strip()
        if not cfg["workers"].get("leads", True):
            raise Refused("the user has work handed out without leads (workers.leads).")
        if session.lead:
            raise Refused("a lead does not start another: hand the parts to agents with delegate.")
        try:
            name = leads.name_for(name)
        except ValueError as exc:
            raise Refused(f"{exc}.") from exc
        if agents.find(name):
            raise Refused(f"{name} is an agent's name: call the lead by what it looks after.")
        if not task:
            raise Refused("a lead needs something to do.")
        if not root:
            raise Refused("No project is open: open the one it should work on first (/project).")
        if not any(a.installed for a in agents.load(cfg)):
            raise Refused("No agent can be started here, so it would have nobody to hand work to: daex agent list.")
        if depth is not None:
            self.hold(session, depth)
        chat = self.top(session)
        lead = next((w for w in self.workers(chat) if w.lead and w.row.name == name and w.row.root == root), None)
        known = lead is not None
        if lead is None:
            row = new_row(portal.log, "worker", root, adopt=False, title=title_of(called or "") or title_of(task), mode=mode, agent="lead", role="lead",
                          name=name, parent=chat.row.id, own_mode="1" if chat.row.mode != mode else "")
            lead = portal.sessions[row.id] = Session(row, portal.settings(), {}, portal.log, self)
        try:
            await asyncio.to_thread(worktree.hide, Path(root))
            await lead.start()
        except (worktree.WorktreeError, RuntimeError, OSError) as exc:
            if not known:
                await portal.delete_session(lead.row.id)
            raise Refused(sentence(exc)) from exc
        self._task(lead, task, depth)
        self.post(root, "handoff", self.USER if depth is None else self._who(session), self._who(lead), task)
        if not known:
            notes = len(leads.entries(Path(root), name))
            session.say(events.WORKER_STATUS, session=lead.row.id, agent="lead", state="working", task=task,
                        text=f"{title(lead.row)} is on it: {lead.row.title}" + (f"\nIt knows this project: {notes} note(s)." if notes else ""))
        return lead, known

    async def land(self, worker: Session) -> tuple[bool, str]:
        row = worker.row
        if worker.pending:
            return False, "It is still working: land it when it is done."
        lead = self._session(row.parent)
        try:
            had = await asyncio.to_thread(worktree.changes, Path(row.root), Path(row.worktree), row.branch) if lead and lead.lead else None
            landed, text = await asyncio.to_thread(worktree.land, Path(row.root), Path(row.worktree), row.branch, row.agent)
        except worktree.WorktreeError as exc:
            landed, text = False, f"Not landed: {exc}."
        worker.say(events.WORKER_STATUS, session=row.id, agent=row.agent, state="landed" if landed else "failed", text=text)
        if landed:
            self.post(row.root, "note", self._who(worker), self.USER, text)
            if lead and lead.lead:
                self._landed(lead, worker, had)
        return landed, text

    def _landed(self, lead: Session, worker: Session, had: dict | None) -> None:
        """Its lead remembers what came in, whether or not it ever thinks of it again."""
        last = self.portal.log.latest(worker.stream, (events.MESSAGE_FINAL,))
        said = title_of(str((last or {}).get("data", {}).get("text") or ""))
        files = [f for f in (had or {}).get("files") or []]
        try:
            leads.remember(Path(worker.row.root), lead.row.name, f"{worker.row.title}: {said}" if said else worker.row.title, files, "landed")
        except OSError as exc:
            log.info("%s could not note what landed: %s", lead.row.name, exc)

    # ---- what they may use ----
    def spending(self, rows: list) -> dict[str, dict]:
        """Per chat with agents, for the list of sessions: what they used, and the limits, if any."""
        parents = {r.id: r.parent for r in rows}
        used: dict[str, dict] = {}
        for row in rows:
            live = self.portal.sessions.get(row.id)
            spent = live.spent if live else json.loads(row.spent or "{}")
            at, seen = row.id, set()
            while parents.get(at) in parents and at not in seen:
                seen.add(at)
                at = parents[at]
            if spent:
                used[at] = budget.add(used.get(at, {}), spent)
        by_id, usual = {r.id: r for r in rows}, self._usual() if used else {}
        return {chat: {"used": budget.words(total), "budget": budget.against(total, limit) if (limit := self._limits(by_id[chat], usual)[0]) else ""}
                for chat, total in used.items()}

    def used(self, chat: Session) -> dict:
        """By its agents, those at work now included."""
        total = chat.spent
        for s in self.under(chat):
            total = budget.add(total, s.spent)
            if s.since is not None:
                total = budget.add(total, {"seconds": time.monotonic() - s.since})
        return total

    @staticmethod
    def _usual() -> dict:
        try:
            return budget.parse(str((daexconfig.load().get("workers") or {}).get("budget") or ""))
        except ValueError:  # said by daexconfig.validate
            return {}

    def _limits(self, row, usual: dict | None = None) -> tuple[dict, dict]:
        """What its agents may use in all, and by how much that grows when the user lets them go on."""
        if row.budget:
            saved = json.loads(row.budget)
            return saved["limit"], saved["step"]
        limit = self._usual() if usual is None else usual
        return limit, limit

    def _set_limit(self, chat: Session, limit: dict, step: dict) -> None:
        chat.row.budget = json.dumps({"limit": limit, "step": step})
        self.portal.log.set_spending(chat.row)
        self.warned.discard(chat.row.id)
        self.enough.discard(chat.row.id)

    def check(self, chat: Session) -> list[str]:
        """What of the budget is used up. The user is asked, once, when something is; and told shortly before."""
        limit, step = self._limits(chat.row)
        if not limit or chat.row.agent:
            return []
        used, me = self.used(chat), chat.row.id
        gone = budget.over(used, limit)
        if not gone:
            if me not in self.warned and budget.over(used, limit, budget.WARN):
                self.warned.add(me)
                chat.say(events.WORKER_STATUS, session=me, agent="", state="budget",
                         text=f"Your agents have used {budget.against(used, limit)}. You are asked before anything new once it is used up.")
            return []
        if me in self.enough or me in self.cards:
            return gone
        more = budget.words({k: step.get(k, limit[k]) for k in gone})
        lines = [f"used so far: {budget.words(used)}", *(f"  {name_of(s.row)}: {budget.words(s.spent)}" for s in self.under(chat)[:12] if s.spent),
                 f"Yes: {more} more. No: nothing new is started; what runs now goes on until it is done.", "/budget sets another limit."]
        until, request = time.time() + ASK_AGAIN, events.new_id("a")
        self.cards[me] = {"id": request, "until": until}
        chat.publish({"v": events.V, "id": 0, "ts": events.now(), "stream": chat.stream, "actor": events.SYSTEM, "type": events.APPROVAL_REQUEST,
                      "data": {"id": request, "turn": None, "tool": BUDGET, "summary": f"let your agents go on: they have used {budget.against(used, limit)}",
                               "detail": "\n".join(lines), "risk": "execute", "project": chat.row.root,
                               "expires": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(until))}})
        return gone

    def hold(self, session: Session, depth: int) -> None:
        """Nothing new is handed out on a budget that is used up."""
        chat = self.top(session)
        if not self.check(chat):
            return
        if chat.row.id in self.enough:
            raise Refused("the agents' budget is used up, and the user said no to more. Do without, and say what is left to do (they can "
                          "raise it with /budget).")
        self.held[chat.row.id][session.row.id] = depth
        raise Refused("the agents' budget is used up. The user is being asked whether they may go on, and you are told if so: say what is "
                      "held back, and end your turn.")

    def decide_budget(self, connection: Connection, data: dict) -> bool:
        """The user's answer to that question, if it is one."""
        me = next((c for c, card in self.cards.items() if card["id"] == data.get("id")), None)
        if me is None or data.get("decision") not in ("approve", "deny"):
            return False
        chat, yes = self._session(me), data["decision"] == "approve"
        if chat is None:
            return False
        if yes:
            (limit, step), used = self._limits(chat.row), self.used(chat)
            gone = budget.over(used, limit)
            more = {k: step.get(k, limit[k]) for k in gone}
            self._set_limit(chat, {**limit, **{k: used.get(k, 0) + more[k] for k in gone}}, step)
            self._settle(chat, "approved", connection.who, connection.id)
            self._go_on(chat, budget.words(more))
        else:
            self._settle(chat, "denied", connection.who, connection.id)
            self._enough(chat)
        return True

    def _enough(self, chat: Session) -> None:
        """No more: a lead that was waiting to go on has its outcome, which is this."""
        self.enough.add(chat.row.id)
        for who in self.held.pop(chat.row.id, {}):
            lead = self._session(who)
            above = self._session(lead.row.parent) if lead and lead.lead else None
            if above and lead.owed is not None and not lead.pending and not any(w.due for w in self.workers(lead)):
                above.inbox.append(self._letter(lead, "blocked", "The agents' budget is used up and the user said no to more, so the rest was not done.", lead.owed))
                lead.owed = None
                self.portal._later(self.deliver(above))

    def _settle(self, chat: Session, how: str, by: str, connection: str | None) -> None:
        card = self.cards.pop(chat.row.id, None)
        if card:
            chat.publish({"v": events.V, "id": 0, "ts": events.now(), "stream": chat.stream, "actor": events.SYSTEM if by == "core" else events.USER,
                          "type": events.APPROVAL_DECISION, "data": {"id": card["id"], "turn": None, "decision": how, "by": by,
                                                                     "connection": connection, "always": False}})

    def _go_on(self, chat: Session, more: str) -> None:
        async def tell(session: Session, depth: int | None) -> None:
            await session.start()
            if session.row.agent:
                self._task(session, GO_ON.format(more=more), depth)
            else:
                session.ask(GO_ON.format(more=more))
        for who, depth in self.held.pop(chat.row.id, {}).items():
            if session := self._session(who):
                self.portal._later(tell(session, depth))

    def client_budget(self, session: Session, connection: Connection, data: dict) -> None:
        """Set how much the chat's agents may use from now on, or say where they stand."""
        chat, wanted = self.top(session), data.get("limit")
        used = self.used(chat)
        if isinstance(wanted, str) and wanted.strip():
            try:
                step = budget.parse(wanted)
            except ValueError as exc:
                return self._say(session, connection, sentence(exc))
            self._set_limit(chat, {k: used.get(k, 0) + n for k, n in step.items()}, step)
            self._settle(chat, "approved", connection.who, connection.id)
            self._go_on(chat, budget.words(step) if step else "as much as they need, with no limit")
            text = f"Your agents may use {budget.words(step)} from here on, and you are asked before more." if step else "No limit on what your agents use."
        else:
            limit = self._limits(chat.row)[0]
            text = f"Your agents have used {budget.words(used)}." + (
                f" The limit: {budget.against(used, limit)}." if limit else " There is no limit: /budget 2h, 20 turns, 500k tokens or $5 sets one.")
            step = limit
        silent = sorted({title(s.row) for s in self.under(chat) if s.spent.get("turns") and not any(s.spent.get(k) for k in ("tokens", "cost"))})
        if silent and set(step) & {"tokens", "cost"}:
            text += f" {', '.join(silent)} do{'es' if len(silent) == 1 else ''} not report tokens or cost: add a limit in time or turns."
        self._say(session, connection, text)

    def _say(self, session: Session, connection: Connection, text: str) -> None:
        connection.put(self._notice(session, events.WORKER_STATUS, {"session": None, "agent": "", "state": "budget", "text": text}))

    async def watch_budgets(self) -> None:
        """What is running uses time while nothing is said of it."""
        while True:
            await asyncio.sleep(COUNT_EVERY)
            try:
                for chat in {self.top(s).row.id for s in list(self.portal.sessions.values()) if s.row.agent and s.pending}:
                    self.check(self._session(chat))
                for me, card in list(self.cards.items()):
                    if card["until"] < time.time() and (chat := self._session(me)):
                        self._settle(chat, "expired", "core", None)
                        self._enough(chat)
            except Exception:  # counting must not stop for one session's trouble
                log.exception("looking at the budgets failed")

    # ---- what a client asks ----
    async def client_start(self, session: Session, connection: Connection, data: dict) -> None:
        try:
            root = resolve_project(data["project"], connection.who == "local") if data.get("project") else session.row.root
            mode = data.get("mode") if data.get("mode") in ("read", "ask", "auto") else session.row.mode
            if data.get("lead"):
                lead, known = await self.assign(self.top(session), data["lead"], data.get("task"), root, mode)
                if known:
                    self._say(session, connection, f"{title(lead.row)} has it.")
                return
            await self.start(session, data.get("agent"), data.get("task"), root, mode, connection.who)
        except (Refused, ValueError) as exc:
            self._tell(session, connection, str(data.get("agent") or ""), None, sentence(exc))

    async def client_land(self, session: Session, connection: Connection) -> None:
        row = session.row
        if session.lead:
            return self._tell(session, connection, "", row.id, "A lead changes nothing itself: land the work of its agents, in their sessions.")
        if not row.agent:
            return self._tell(session, connection, "", row.id, "This is not an agent's session: there is nothing to land.")
        if session.pending:
            return self._tell(session, connection, row.agent, row.id, (await self.land(session))[1])
        await self.land(session)

    @staticmethod
    def _notice(session: Session, kind: str, data: dict) -> dict:
        """For one connection, or for the moment: not on the record."""
        return {"v": events.V, "id": 0, "ts": events.now(), "stream": session.stream,
                "scope": {"conversation": "none", "visibility": "private"}, "actor": events.SYSTEM,
                "type": kind, "data": data}

    def _tell(self, session: Session, connection: Connection, agent: str, about: str | None, text: str) -> None:
        connection.put(self._notice(session, events.WORKER_STATUS,
                                    {"session": about, "agent": agent, "state": "failed", "text": text}))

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
        if session.row.agent:  # a worker speaks with the others, and no more: it hands out nothing
            if action == "team":
                return self._roster(session)
            if action == "send":
                return await self._send(session, data)
        if session.row.agent and not session.lead:
            raise Refused(f"an agent may not {action}.")
        if action == "list":
            return self.describe(session, data.get("worker"))
        turn = data.get("turn")
        depth = (session.depths.get(turn) or session.reports.get(turn) or 0) + 1
        if action in ("start", "tell", "assign"):
            most = int((daexconfig.load().get("workers") or {}).get("chain") or 0)
            if most and depth > most:
                raise Refused(f"{most} rounds of work have passed since the user last said something. Tell them where "
                              "it stands and what you would do next, and let them say whether to go on.")
        if action == "start":
            worker, note = await self.start(session, data.get("agent"), data.get("task"), session.row.root,
                                            session.row.mode, "icarus", depth, data.get("title"))
            return (f"Started {name_of(worker.row)}. You will be told when it is done, so do not wait for it or check "
                    "on it: say that it is on it, and end your turn." + (f" ({note})" if note else ""))
        if action == "assign":
            lead, known = await self.assign(session, data.get("lead"), data.get("task"), session.row.root, session.row.mode, depth, data.get("title"))
            return (f"{name_of(lead.row)} {'has it, after what it is doing' if known else 'is on it'}. It hands out the parts itself. You will be told when all of it is "
                    "done, so do not wait for it or check on it: say that it is on it, and end your turn.")
        worker = self.find(session, data.get("worker"), all_=action in ("land",))
        name = name_of(worker.row)
        if action == "tell":
            text = str(data.get("text") or "").strip()
            if not text:
                raise Refused("there is nothing to tell it.")
            for ask in [a for a in self.asks.values() if a.asker is worker and a.of is session]:
                if ask.waiting:
                    self._answered(ask, text)
                    return f"{name} has your answer, and goes on."
                self.asks.pop(ask.id)  # it went on without: this is something new to do, or the answer
            self.hold(session, depth)
            if not worker.pending and not worker.lead:
                self.room()
            queued = bool(worker.pending)
            await worker.start()
            self._task(worker, text, depth)
            self.post(worker.row.root, "ask", self._who(session), self._who(worker), text)
            return f"{name} {'gets it after what it is doing' if queued else 'is on it'}. You will be told when it is done."
        if action == "stop":
            if not worker.pending:
                return f"{name} is not working."
            for w in (worker, *(self.under(worker) if worker.lead else ())):
                w.reports.clear()  # he knows
                w.due, w.owed = 0, None
                if w.pending:
                    w.stop_turn()
            return f"{name} is told to stop. What it had changed is still in its copy."
        if action == "land":
            return (await self.land(worker))[1]
        raise Refused(f"{action} is not something the Portal does.")

    def workers(self, session: Session) -> list[Session]:
        """Those started from this session, the latest first. One from before the Portal's start has no Session yet."""
        return [self._session(row.id) for row in self.portal.log.sessions() if row.agent and row.parent == session.row.id]

    def _session(self, session_id: str) -> Session | None:
        if session_id not in self.portal.sessions:
            row = self.portal.log.session(session_id)
            if row is None:
                return None
            self.portal.sessions[session_id] = Session(row, self.portal.settings(), {}, self.portal.log, self)
        return self.portal.sessions[session_id]

    @staticmethod
    def _named(rows: list, wanted):
        """The worker's row that a name, or enough of one, means."""
        wanted = str(wanted or "").strip().lower()
        found = [r for r in rows if name_of(r).lower() == wanted] or [r for r in rows if wanted and wanted in name_of(r).lower()]
        if len(found) == 1:
            return found[0]
        names = ", ".join(name_of(r) for r in rows) or "none"
        raise Refused(f"{'several agents match' if found else 'no agent is called'} {wanted or 'that'}. There are: {names}.")

    def find(self, session: Session, wanted, all_: bool = False) -> Session:
        """One of its own by name; `all_`: or of its leads'."""
        return self._session(self._named([w.row for w in (self.under(session) if all_ else self.workers(session))], wanted).id)

    # ---- what workers say to each other ----
    def _others(self, session: Session) -> list[Session]:
        """The agents started from the same chat, on the same project."""
        return [self._session(r.id) for r in self.portal.log.sessions()
                if r.agent and r.parent == session.row.parent and r.root == session.row.root and r.id != session.row.id]

    def _roster(self, session: Session) -> str:
        boss = self._boss(session)
        lines = [f"You are {name_of(session.row)}. {boss} handed out the work" + (", and speaks with the user." if boss == "icarus" else ", as the lead of this feature.")]
        for other in self._others(session)[:20]:
            lines.append(f"{name_of(other.row)}: {'working' if other.pending else 'free'}; its task: {other.row.title}")
        if len(lines) == 1:
            lines.append("No other agent works on this.")
        return "\n".join(lines) + self._read(session)

    def _boss(self, session: Session) -> str:
        above = self._session(session.row.parent)
        return name_of(above.row) if above and above.row.agent else "icarus"

    @staticmethod
    def _read(session: Session) -> str:
        """The messages that wait for it, which are read by this."""
        letters, session.letters = session.letters, []
        return "".join(f"\n\n{m['from']} left you this: {m['text']}" for m in letters)

    def _allow(self, session: Session, to: str, text: str, depth: int) -> None:
        """One more message between agents, or why not (ADR-0002, section 6)."""
        cfg, chat = daexconfig.load().get("workers") or {}, self.top(session).row.id
        if not cfg.get("talk", True):
            raise Refused("the user has agents work without messages (workers.talk).")
        chain, most = int(cfg.get("chain") or 0), int(cfg.get("messages") or 0)
        if chain and depth > chain:
            raise Refused(f"{chain} rounds have passed since the user last said something. Go on without an answer, "
                          "and say in your reply what you could not settle.")
        sent, now = self.sent[chat], time.monotonic()
        while sent and sent[0][0] < now - WINDOW:
            sent.popleft()
        what = (session.row.id, to, " ".join(text.lower().split()))
        if any(w == what for _, w in sent):
            raise Refused("you sent it just that already. Go on with what you know.")
        if not sent:
            self.paused.discard(chat)
        if most and len(sent) >= most:
            if chat not in self.paused:
                self.paused.add(chat)
                said = (f"Your agents have sent each other {most} messages in ten minutes, so no more are passed on for now. "
                        "Say something here to let them go on (workers.messages is the limit).")
                parent = self._session(chat)
                if parent:
                    parent.say(events.WORKER_STATUS, session=session.row.id, agent=session.row.agent, state="paused", text=said)
            raise Refused(f"{most} messages were sent in ten minutes, the most allowed. Go on without an answer, and "
                          "say in your reply what you could not settle.")
        sent.append((now, what))

    async def _send(self, session: Session, data: dict) -> str:
        text, kind = str(data.get("text") or "").strip(), data.get("kind") or "ask"
        if kind not in ("ask", "note"):
            raise Refused("a message is an ask or a note.")
        if not text:
            raise Refused("there is nothing to send.")
        if len(text) > MESSAGE_CHARS:
            raise Refused(f"it is {len(text)} characters, and a message has at most {MESSAGE_CHARS}. Say it shorter, or say where to look.")
        wanted = str(data.get("to") or "").strip().lower()
        to_icarus = wanted in ("icarus", self._boss(session))  # or the lead it works for
        of = self._session(session.row.parent) if to_icarus else self._session(self._named([o.row for o in self._others(session)], wanted).id)
        if of is None:
            raise Refused("the chat you were started from is gone.")
        if kind == "ask":  # two that wait for each other would wait for nothing
            at, seen = of, set()
            while at and at not in seen:
                seen.add(at)
                at = next((a.of for a in self.asks.values() if a.asker is at and a.waiting), None)
                if at is session:
                    raise Refused(f"{name_of(of.row)} is waiting for an answer that needs you. Leave it a note instead, and go on.")
        turn = data.get("turn")
        begun = session.questions.get(turn)
        depth = (session.reports.get(turn) or (begun.depth if begun else 0)) + 1
        self._allow(session, of.row.id, text, depth)
        if kind == "ask" and not of.pending:
            self.hold_quietly(session)
        name, me = self._boss(session) if to_icarus else name_of(of.row), name_of(session.row)
        if kind == "note":
            self.post(session.row.root, "note", self._who(session), self._who(of), text)
            if to_icarus:
                of.inbox.append(self._letter(session, "note", text, depth))
            else:
                of.letters.append({"from": me, "text": text})
            return f"{name} will read it when it next takes something up." + self._read(session)

        ask = Ask(events.new_id("q"), session, of, text, depth, session.reports.get(turn), asyncio.get_running_loop().create_future())
        if not to_icarus and not of.pending and not of.lead:
            self.room_for(ask)
        self.asks[ask.id] = ask
        self.post(session.row.root, "ask", self._who(session), self._who(of), text)
        session.doing = f"waiting for {name}"
        try:
            if to_icarus:
                of.inbox.append(self._letter(session, "ask", text, depth))
                self.portal._later(self.deliver(of))
            else:
                await of.start()
                of.ask(QUESTION.format(text=text, name=me), f"{PEER}{ask.id}")
        except RuntimeError as exc:
            self.asks.pop(ask.id, None)
            raise Refused(str(exc)) from exc
        wait = int((daexconfig.load().get("workers") or {}).get("wait") or 50)
        try:
            answer = await asyncio.wait_for(asyncio.shield(ask.answer), wait)
            return f"{name} answers: {answer}" + self._read(session)
        except asyncio.TimeoutError:
            ask.waiting = False
            return (f"No answer from {name} in {wait} seconds. Go on with what you can. If it answers later, you are told: "
                    "if you cannot go on without it, say so and end your turn." + self._read(session))

    def hold_quietly(self, session: Session) -> None:
        """A question that would wake another, on a budget that is used up."""
        if self.check(self.top(session)):
            raise Refused("the agents' budget is used up. Go on without an answer, and say in your reply what you could not settle.")

    def room_for(self, ask: Ask) -> None:
        self.asks[ask.id] = ask  # its asker does nothing meanwhile, so it leaves room for the other
        try:
            self.room()
        finally:
            self.asks.pop(ask.id, None)

    def _letter(self, session: Session, kind: str, text: str, depth: int) -> dict:
        return {"name": name_of(session.row), "title": title(session.row),
                "session": session.row.id, "kind": kind, "text": text, "depth": depth}

    def _answered(self, ask: Ask, text: str) -> None:
        self.asks.pop(ask.id, None)
        if len(text) > MESSAGE_CHARS:
            text = text[:MESSAGE_CHARS - 1] + "…"
        self.post(ask.asker.row.root, "reply", self._who(ask.of), self._who(ask.asker), text)
        ask.of.inbox = [m for m in ask.of.inbox if not (m["kind"] == "ask" and m["session"] == ask.asker.row.id)]
        if ask.waiting:
            if not ask.answer.done():
                ask.answer.set_result(text)
            return
        name = "icarus" if not ask.of.row.agent else name_of(ask.of.row)
        ask.asker.letters.append({"from": name, "text": text, **({} if ask.dropped else {"late": ask})})
        self.portal._later(self.deliver(ask.asker))

    def describe(self, session: Session, wanted=None, peek: bool = False) -> str:
        """Where they stand; of one, its whole last reply. `peek`: what they reported is still to be told."""
        chosen = [self.find(session, wanted, all_=True)] if wanted else self.workers(session)[:20]
        lines = []
        for w in chosen:
            name = name_of(w.row)
            waits = next((e["data"]["summary"] for e in self.portal.log.pending_approvals(w.row.id)), "")
            last = self.portal.log.latest(w.stream, (events.MESSAGE_FINAL, events.ERROR))
            said = str((last or {}).get("data", {}).get("text") or (last or {}).get("data", {}).get("message") or "")
            held = next((a for a in self.asks.values() if a.asker is w and a.waiting and a.of is session), None)
            state = (f"waits for your answer (message_worker): {held.text}" if held else f"waits for the user to approve: {waits}" if waits else f"working: {w.doing or 'thinking'}" if w.pending
                     else "has not answered yet" if not last else "done" if last["type"] == events.MESSAGE_FINAL and last["data"].get("done") else "did not finish")
            lines.append(f"{name} ({w.row.title}): {state}" + (f"; its agents: {', '.join(name_of(u.row) + (' at work' if u.pending else '') for u in self.workers(w)[:8]) or 'none yet'}" if w.lead else ""))
            if wanted and said:
                lines.append(f"Its last reply:\n{said}")
            elif said and not w.pending:
                lines.append(f"  {title_of(said)}")
            if not w.pending and not peek:  # told now: the report would say it again
                session.inbox = [m for m in session.inbox if m["name"] != name or m["kind"] in ("ask", "note")]
        return "\n".join(lines) or "No worker has been started from this conversation."

    # ---- when a turn ends ----
    def ended(self, session: Session, event: dict) -> None:
        """A session's turn is over: a worker's is reported; Icarus may be free for reports."""
        data, row = event["data"], session.row
        finished = event["type"] == events.MESSAGE_FINAL and bool(data.get("done"))
        text, kind = str(data.get("text") or data.get("message") or ""), "done" if finished else "blocked"
        why = "" if finished else events.UNFINISHED.get(str(data.get("reason")), "")
        if why and why not in text:
            text = f"{why}\n\n{text}".strip()
        if not session.row.agent:
            reported = session.depths.pop(data.get("turn"), None) is not None
            self.check(session)
            root = session.from_team.pop(data.get("turn"), "")
            if root or (reported and row.root):  # the rest of what he says is between him and the user
                self.post(root or row.root, "reply" if root and finished else "note" if finished else "blocked",
                          self._who(session), self.USER, text)
            return
        depth = session.reports.pop(data.get("turn"), None)
        session.due = max(0, session.due - (depth is not None))
        self.check(self.top(session))
        stopped = event["type"] == events.ERROR and data.get("code") == "stopped"  # by the user, or by Icarus
        for ask in self.asks.values():  # its turn is over: an answer it did not wait for may still start another
            if ask.asker is session and (stopped or ask.waiting):
                ask.waiting, ask.dropped = False, True
        question = session.questions.pop(data.get("turn"), None)
        if question:  # another agent's: the answer is for it alone
            if question.id in self.asks:
                self._answered(question, text if finished else f"(It could not answer: {text})")
            return
        if session.lead:
            reported = session.depths.pop(data.get("turn"), None)
            session.owed = max((d for d in (depth, session.owed) if d is not None), default=None)
            if not stopped and (any(w.due for w in self.workers(session)) or session.wakes or session.row.id in self.held.get(self.top(session).row.id, {})):
                return self.post(row.root, "note", self._who(session), self.USER, text)  # more of it is still to come
            depth, session.owed = session.owed, None
            if depth is not None and reported is not None:
                depth = max(depth, reported)
        changes = {"changes": data["changes"]} if data.get("changes") else {}
        parent = self.portal.sessions.get(row.parent)
        self.post(row.root, kind, self._who(session),
                  self.USER if depth is None or parent is None else self._who(parent), text, **changes)
        if depth is None or parent is None or parent.deleted:
            return  # the user gave it this one, and follows it
        parent.inbox.append({"name": name_of(row), "title": title(row), "session": row.id, "kind": kind,
                             "text": text if len(text) <= MESSAGE_CHARS else
                             text[:MESSAGE_CHARS] + f"… (cut: workers with worker {name_of(row)} gives all of it)",
                             "depth": depth, **changes})
        self.portal._later(self.deliver(parent))

    async def deliver(self, session: Session) -> None:
        """Give Icarus, or a lead, the reports that wait, all at once, if he is not answering something.
        A worker gets the answers that came too late for the turn that asked."""
        if session.row.agent and (await self._late(session) or not session.lead):
            return
        if not session.wakes or session.pending or session.delivering or session.deleted:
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

    async def _late(self, session: Session) -> bool:
        """Whether that began a turn."""
        late = next((m for m in session.letters if "late" in m), None)
        if late is None or session.pending or session.deleted:
            return False
        session.letters.remove(late)
        ask, chain = late["late"], int((daexconfig.load().get("workers") or {}).get("chain") or 0)
        if (chain and ask.depth >= chain) or self.check(self.top(session)):  # enough: it reads this when somebody next speaks to it
            session.letters.append({"from": late["from"], "text": late["text"]})
            return False
        await session.start()
        self._task(session, LATE.format(text=late["text"], name=late["from"], asked=ask.text[:200]),
                   None if ask.report is None else ask.depth)
        return True
