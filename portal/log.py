"""SQLite: the sessions, and the event log every core event is written to before it is sent.

Event ids are numbered here, per stream, so they keep counting across restarts and a client
can ask for everything after the last id it saw. The log keeps the latest KEEP events per
stream (ADR-0003 leaves retention open).
"""

import json
import sqlite3
import time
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
        """)
        path.chmod(0o600)

    def close(self) -> None:
        self.db.close()

    # ---- sessions ----
    def add_session(self, row: SessionRow) -> None:
        self.db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (row.id, row.conversation, row.surface, row.root, row.memory,
                         row.created, row.active))

    def session(self, session_id: str) -> SessionRow | None:
        found = self.db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return SessionRow(*found) if found else None

    def find(self, surface: str, root: str | None = None) -> SessionRow | None:
        """The latest session of this surface kind, for this folder if one is given."""
        sql, args = "SELECT * FROM sessions WHERE surface = ?", [surface]
        if root is not None:
            sql, args = sql + " AND root = ?", args + [root]
        found = self.db.execute(sql + " ORDER BY active DESC LIMIT 1", args).fetchone()
        return SessionRow(*found) if found else None

    def sessions(self) -> list[SessionRow]:
        return [SessionRow(*r) for r in self.db.execute("SELECT * FROM sessions ORDER BY active DESC")]

    def touch(self, session_id: str, conversation: str | None = None) -> None:
        if conversation:
            self.db.execute("UPDATE sessions SET active = ?, conversation = ? WHERE id = ?",
                            (time.time(), conversation, session_id))
        else:
            self.db.execute("UPDATE sessions SET active = ? WHERE id = ?", (time.time(), session_id))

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

    def since(self, stream: str, after: int) -> list[dict]:
        rows = self.db.execute("SELECT body FROM events WHERE stream = ? AND id > ? ORDER BY id",
                               (stream, after))
        return [json.loads(body) for (body,) in rows]
