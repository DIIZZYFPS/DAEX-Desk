"""SQLite: the sessions, and the event log every core event is written to before it is sent.

Event ids are numbered here, per stream, so they keep counting across restarts and a client
can ask for everything after the last id it saw. The log keeps the latest KEEP events per
stream (ADR-0003 leaves retention open).
"""

import json
import sqlite3
import time
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path

KEEP = 5_000


@dataclass
class SessionRow:
    id: str
    conversation: str
    surface: str
    root: str
    memory: str  # the worker's conversation file
    created: float
    active: float
    title: str = ""  # its first question, to pick it from a list by; "" until one is asked
    mode: str = "ask"  # the permission mode (gate.MODES)
    agent: str = ""  # who answers: "" is Icarus, else one of agents.py's (a worker)
    parent: str = ""  # the session it was started from
    role: str = ""  # worker, or lead: it splits up a feature and hands out the parts (ADR-0002)
    worktree: str = ""  # a worker's copy of the project, and the branch it is on
    branch: str = ""
    own_mode: str = ""  # "1": an agent's, switched by hand, so it does not follow its chat's
    grants: str = ""  # kinds of request the user allowed (gate.KINDS), comma-separated; "team:KIND" for its agents
    name: str = ""  # a lead's; the others are called as their copies are
    spent: str = ""  # what it used (budget.py), as JSON; of a chat: what its agents that are gone did
    budget: str = ""  # a chat's: {"limit": ..., "step": ...} as JSON; "": the config's
    place: str = ""  # a gated session's: where on a chat platform it is (places.py); "": one of the user's own


class Log:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(path, isolation_level=None)  # autocommit; one writer
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, conversation TEXT NOT NULL, surface TEXT NOT NULL,
                root TEXT NOT NULL, memory TEXT NOT NULL, created REAL NOT NULL, active REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                stream TEXT NOT NULL, id INTEGER NOT NULL, type TEXT NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY (stream, id));
            CREATE TABLE IF NOT EXISTS approvals (
                id TEXT PRIMARY KEY, session TEXT NOT NULL, event_id INTEGER NOT NULL,
                body TEXT NOT NULL, tool TEXT NOT NULL, summary TEXT NOT NULL, risk TEXT NOT NULL,
                requested TEXT NOT NULL, expires TEXT NOT NULL,
                decision TEXT, by TEXT, connection TEXT, decided TEXT, always INTEGER);
        """)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(sessions)")}
        if "title" not in have:  # a log from before sessions were kept apart
            self.db.execute("ALTER TABLE sessions ADD COLUMN title TEXT NOT NULL DEFAULT ''")
            for (session_id,) in self.db.execute("SELECT id FROM sessions").fetchall():
                self.db.execute("UPDATE sessions SET title = ? WHERE id = ?",
                                (self._first_question(session_id), session_id))
        if "mode" not in have:
            self.db.execute("ALTER TABLE sessions ADD COLUMN mode TEXT NOT NULL DEFAULT 'ask'")
        for column in ("agent", "parent", "role", "worktree", "branch", "own_mode", "grants", "name", "spent", "budget", "place"):
            if column not in have:
                self.db.execute(f"ALTER TABLE sessions ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        path.chmod(0o600)

    def close(self) -> None:
        self.db.close()

    # ---- sessions ----
    def add_session(self, row: SessionRow) -> None:
        self.db.execute("INSERT INTO sessions VALUES (" + ", ".join("?" * 20) + ")",
                        (row.id, row.conversation, row.surface, row.root, row.memory,
                         row.created, row.active, row.title, row.mode,
                         row.agent, row.parent, row.role, row.worktree, row.branch, row.own_mode, row.grants,
                         row.name, row.spent, row.budget, row.place))

    def remove_session(self, session_id: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.db.execute("DELETE FROM events WHERE stream = ?", (f"session:{session_id}",))

    def asked(self, session_id: str) -> bool:
        """Whether anything was ever asked in it: if not, it was a window opened and closed."""
        return self.db.execute("SELECT 1 FROM events WHERE stream = ? AND type = 'message.user' LIMIT 1",
                               (f"session:{session_id}",)).fetchone() is not None

    def _first_question(self, session_id: str) -> str:
        """Of the conversation it holds now: what came before a reset is not it."""
        stream = f"session:{session_id}"
        found = self.db.execute(
            "SELECT body FROM events WHERE stream = ? AND type = 'message.user' AND id > "
            "(SELECT COALESCE(MAX(id), 0) FROM events WHERE stream = ? AND type = 'session.reset') "
            "ORDER BY id LIMIT 1", (stream, stream)).fetchone()
        return title_of(json.loads(found[0])["data"].get("text", "")) if found else ""

    def set_title(self, session_id: str, title: str) -> None:
        self.db.execute("UPDATE sessions SET title = ? WHERE id = ?", (title, session_id))

    def set_mode(self, session_id: str, mode: str) -> None:
        self.db.execute("UPDATE sessions SET mode = ? WHERE id = ?", (mode, session_id))

    def set_allowed(self, row: SessionRow) -> None:
        """How it asks: its mode, whether that is its own, and the kinds that need no asking."""
        self.db.execute("UPDATE sessions SET mode = ?, own_mode = ?, grants = ? WHERE id = ?",
                        (row.mode, row.own_mode, row.grants, row.id))

    def set_spending(self, row: SessionRow) -> None:
        self.db.execute("UPDATE sessions SET spent = ?, budget = ? WHERE id = ?", (row.spent, row.budget, row.id))

    def set_parent(self, session_id: str, parent: str) -> None:
        self.db.execute("UPDATE sessions SET parent = ? WHERE id = ?", (parent, session_id))

    def session(self, session_id: str) -> SessionRow | None:
        found = self.db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return SessionRow(*found) if found else None

    def find(self, surface: str, root: str | None = None) -> SessionRow | None:
        """The latest session of this surface kind, for this folder if one is given."""
        sql, args = "SELECT * FROM sessions WHERE surface = ? AND place = ''", [surface]
        if root is not None:
            sql, args = sql + " AND root = ?", args + [root]
        found = self.db.execute(sql + " ORDER BY active DESC LIMIT 1", args).fetchone()
        return SessionRow(*found) if found else None

    def at(self, place: str) -> SessionRow | None:
        """The gated session of this place."""
        found = self.db.execute("SELECT * FROM sessions WHERE place = ? ORDER BY active DESC LIMIT 1", (place,)).fetchone()
        return SessionRow(*found) if found else None

    def sessions(self) -> list[SessionRow]:
        return [SessionRow(*r) for r in self.db.execute("SELECT * FROM sessions ORDER BY active DESC")]

    def set_root(self, session_id: str, root: str) -> None:
        self.db.execute("UPDATE sessions SET root = ? WHERE id = ?", (root, session_id))

    def touch(self, session_id: str, conversation: str | None = None) -> None:
        if conversation:
            self.db.execute("UPDATE sessions SET active = ?, conversation = ? WHERE id = ?",
                            (time.time(), conversation, session_id))
        else:
            self.db.execute("UPDATE sessions SET active = ? WHERE id = ?", (time.time(), session_id))

    # ---- approvals: kept apart from the event log, which is trimmed; this is the audit trail ----
    def add_approval(self, session_id: str, event: dict) -> None:
        d = event["data"]
        self.db.execute(
            "INSERT OR IGNORE INTO approvals (id, session, event_id, body, tool, summary, risk, "
            "requested, expires) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (d["id"], session_id, event["id"], json.dumps(event), d["tool"], d["summary"],
             d["risk"], event["ts"], d["expires"]))

    def close_open_approvals(self) -> None:
        """At the Portal's start: requests open when it last stopped died with their workers."""
        self.db.execute("UPDATE approvals SET decision = 'cancelled', by = 'core', decided = ? "
                        "WHERE decision IS NULL", (_now(),))

    def decide_approval(self, data: dict) -> None:
        self.db.execute(
            "UPDATE approvals SET decision = ?, by = ?, connection = ?, decided = ?, always = ? "
            "WHERE id = ? AND decision IS NULL",
            (data.get("decision"), data.get("by"), data.get("connection"), _now(),
             int(bool(data.get("always"))), data.get("id")))

    def pending_approvals(self, session_id: str) -> list[dict]:
        rows = self.db.execute("SELECT body FROM approvals WHERE session = ? AND decision IS NULL "
                               "ORDER BY event_id", (session_id,))
        return [json.loads(body) for (body,) in rows]

    def approvals(self, limit: int = 50) -> list[dict]:
        cols = ("id", "session", "tool", "summary", "risk", "requested", "decision", "by", "decided", "always")
        rows = self.db.execute(f"SELECT {', '.join(cols)} FROM approvals ORDER BY requested DESC LIMIT ?",
                               (limit,))
        return [dict(zip(cols, r)) for r in rows]

    # ---- events ----
    def last(self, stream: str) -> int:
        return self.db.execute("SELECT COALESCE(MAX(id), 0) FROM events WHERE stream = ?",
                               (stream,)).fetchone()[0]

    def append(self, event: dict) -> dict:
        """Give the event the stream's next id, write it, and return it."""
        stream = event["stream"]
        event = {**event, "id": self.last(stream) + 1}
        self.db.execute("INSERT INTO events VALUES (?, ?, ?, ?)",
                        (stream, event["id"], event["type"], json.dumps(event)))
        if event["id"] % 500 == 0:
            self.db.execute("DELETE FROM events WHERE stream = ? AND id <= ?", (stream, event["id"] - KEEP))
        return event

    def latest(self, stream: str, types: tuple[str, ...]) -> dict | None:
        found = self.db.execute(f"SELECT body FROM events WHERE stream = ? AND type IN ({','.join('?' * len(types))}) "
                                "ORDER BY id DESC LIMIT 1", (stream, *types)).fetchone()
        return json.loads(found[0]) if found else None

    def since(self, stream: str, after: int) -> list[dict]:
        rows = self.db.execute("SELECT body FROM events WHERE stream = ? AND id > ? ORDER BY id",
                               (stream, after))
        return [json.loads(body) for (body,) in rows]

    def usage(self) -> dict[str, dict[str, dict]]:
        """Tokens by stream and day (this machine's), of the agents that run here: Icarus and `daex`.
        Each event has its process's count so far, which starts again at 0 with the process."""
        out: dict[str, dict[str, dict]] = {}
        before: dict[str, dict] = {}
        for stream, body in self.db.execute(
                "SELECT stream, body FROM events WHERE type = 'status' AND body LIKE '%\"usage\"%' ORDER BY stream, id"):
            event = json.loads(body)
            context = event["data"].get("context") or {}
            now = context.get("usage")
            if not now:
                continue
            now = {k: int(now.get(k) or 0) for k in ("input", "cached", "output")}
            was = before.get(stream) or dict.fromkeys(now, 0)
            # a new process: its whole count is this one step, which is what the context holds
            if any(now[k] < was[k] for k in now) or now["input"] + now["output"] <= int(context.get("tokens") or 0):
                was = dict.fromkeys(now, 0)
            before[stream] = now
            day = datetime.fromisoformat(event["ts"].replace("Z", "+00:00")).astimezone().date().isoformat()
            at = out.setdefault(stream, {}).setdefault(day, dict.fromkeys(now, 0))
            for k in now:
                at[k] += now[k] - was[k]
        return out


def title_of(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= 80 else text[:79] + "…"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
