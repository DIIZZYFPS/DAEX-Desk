"""The conversation store: every turn, the notes and the summaries, kept across sessions.

One SQLite database holds every conversation, so it outlives a session, a worker and a
surface. ADR-0003 section 2: memory and transcript recall are per conversation. Sessions of
the same conversation (a text session and later a voice one) share it and see each other's
turns. Notes are per conversation, or global when they hold for every conversation (the
`[GLOBAL]` rule ported from Icarus's memory_repo).

    store = Store(path, embedder="http://127.0.0.1:8090/v1")
    archive = store.conversation(conversation_id, session_id, surface, root)
    Memory(archive=archive)          # harness.Archive

What is stored
    entries    one row per exchange (the question and the final answer) and per tool call
               (the call and its output, up to harness.ARCHIVED_OUTPUT_CHARS), with FTS5
    notes      save_note facts, conversation or global, with FTS5
    summaries  the latest summary of a conversation's compacted turns
    vectors    embeddings of entries, filled in the background when an embedder answers

Search ranks by BM25 and, when there are vectors, by cosine similarity too, merged by
reciprocal rank fusion with k=10: the best mix measured in THESIS.md 3.10. Without an
embedder it is keyword search alone.
"""

import json
import queue
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from array import array
from pathlib import Path

from harness import Hit

RRF_K = 10
EMBED_CHARS = 4_000  # of each entry: the embedder's context is 4k tokens a slot
EMBED_RETRY_SECONDS = 60  # after a failure, the embedder is left alone this long
QUERY_INSTRUCTION = "Instruct: Given a question, retrieve earlier conversation passages that help answer it\nQuery: "
NEWS_SEED = 3  # a session joining a conversation is shown its latest exchanges from elsewhere
STOP = set(
    "a an the of to in on for and or is are was were be do does did how what which why where "
    "when who can i my it its this that with from by not only all one you your me we our "
    "there their they them he she his her about into than then so if as at".split()
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, root TEXT, title TEXT, created REAL NOT NULL, active REAL NOT NULL);
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation TEXT NOT NULL, session TEXT,
    surface TEXT, kind TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
    created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS entries_by_conversation ON entries (conversation, id);
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    title, content, content='entries', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
    INSERT INTO entries_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
END;
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation TEXT, content TEXT NOT NULL,
    created REAL NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    content, content='notes', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
    INSERT INTO notes_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TABLE IF NOT EXISTS summaries (
    conversation TEXT PRIMARY KEY, content TEXT NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS vectors (entry_id INTEGER PRIMARY KEY, data BLOB NOT NULL);
"""


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None, timeout=10)  # autocommit
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=10000")
    return db


def fts_query(text: str) -> str:
    """An FTS5 query matching any of the text's words that carry meaning."""
    words = []
    for word in re.findall(r"\w+", text.lower()):
        if len(word) > 1 and word not in STOP and word not in words:
            words.append(word)
    return " OR ".join(f'"{w}"' for w in words[:32])


def _age(created: float) -> str:
    seconds = max(0.0, time.time() - created)
    if seconds < 120:
        return "just now"
    if seconds < 7200:
        return f"{int(seconds // 60)} min ago"
    if seconds < 172_800:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86_400)} days ago"


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _key(content: str) -> str:
    """A piece of the content that is in the window only while the full result is there:
    a stub keeps the first 200 chars (harness.STUB_CHARS), so the key starts past them."""
    return content[100:300] if len(content) > 400 else content


def _around(text: str, words: list[str], limit: int) -> str:
    """`limit` chars of `text` around the first of `words` it contains."""
    lower = text.lower()
    hits = [i for i in (lower.find(w) for w in words) if i >= 0]
    start = max(0, min(hits) - limit // 3) if hits else 0
    piece = text[start : start + limit].strip()
    return ("…" if start else "") + piece + ("…" if start + limit < len(text) else "")


def erase(path: Path, session: str, conversation: str, keep: set[str] = frozenset()) -> None:
    """Delete what a session said and found: its conversation, and the earlier ones it held,
    except those in `keep` (other sessions'). Notes meant for every conversation stay."""
    if not Path(path).exists():
        return
    db = _connect(path)
    try:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        held = {conversation} | {r[0] for r in db.execute(
            "SELECT DISTINCT conversation FROM entries WHERE session = ?", (session,))}
        for c in held - set(keep):
            # The full-text tables only index the others' rows: each entry is taken out by its text.
            db.execute("INSERT INTO entries_fts(entries_fts, rowid, title, content) "
                       "SELECT 'delete', id, title, content FROM entries WHERE conversation = ?", (c,))
            db.execute("INSERT INTO notes_fts(notes_fts, rowid, content) "
                       "SELECT 'delete', id, content FROM notes WHERE conversation = ?", (c,))
            db.execute("DELETE FROM vectors WHERE entry_id IN (SELECT id FROM entries WHERE conversation = ?)", (c,))
            for table, column in (("entries", "conversation"), ("notes", "conversation"),
                                  ("summaries", "conversation"), ("conversations", "id")):
                db.execute(f"DELETE FROM {table} WHERE {column} = ?", (c,))
        db.execute("COMMIT")
    finally:
        db.close()


class Embedder:
    """An OpenAI-style /embeddings endpoint. Quiet when it is down: search goes on without it."""

    def __init__(self, url: str | None, key: str | None = None, model: str | None = None):
        self.url = url.rstrip("/") + "/embeddings" if url else None
        self.key = key  # a hosted embedder's
        self.model = model or "embedding"  # llama.cpp serves the one it has, whatever is asked
        self._down_until = 0.0

    @property
    def available(self) -> bool:
        return self.url is not None and time.time() >= self._down_until

    def embed(self, text: str, timeout: float = 30.0) -> bytes | None:
        """A unit-length float32 vector, or None."""
        if not self.available:
            return None
        body = json.dumps({"input": text[:EMBED_CHARS], "model": self.model}).encode()
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        request = urllib.request.Request(self.url, body, headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                vector = json.load(response)["data"][0]["embedding"]
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, IndexError):
            self._down_until = time.time() + EMBED_RETRY_SECONDS
            return None
        norm = sum(x * x for x in vector) ** 0.5 or 1.0
        return array("f", (x / norm for x in vector)).tobytes()


def _similarities(query: bytes, rows: list[tuple[int, bytes]]) -> list[tuple[float, int]]:
    try:
        import numpy as np
    except ImportError:
        q = array("f")
        q.frombytes(query)
        out = []
        for entry_id, data in rows:
            v = array("f")
            v.frombytes(data)
            if len(v) == len(q):
                out.append((sum(a * b for a, b in zip(q, v)), entry_id))
        return out
    q = np.frombuffer(query, dtype=np.float32)
    rows = [(i, d) for i, d in rows if len(d) == len(query)]
    if not rows:
        return []
    matrix = np.frombuffer(b"".join(d for _, d in rows), dtype=np.float32).reshape(len(rows), -1)
    return list(zip((matrix @ q).tolist(), (i for i, _ in rows)))


class Store:
    def __init__(self, path: Path, embedder: str | None = None, key: str | None = None,
                 model: str | None = None):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = path
        self.db = _connect(path)
        self.db.executescript(SCHEMA)
        path.chmod(0o600)
        self.embedder = Embedder(embedder, key, model)
        self._jobs: "queue.Queue[int | None]" = queue.Queue()
        self._thread: threading.Thread | None = None

    def conversation(self, conversation: str, session: str | None = None,
                     surface: str = "text", root: str | None = None) -> "Conversation":
        now = time.time()
        self.db.execute(
            "INSERT INTO conversations VALUES (?, ?, NULL, ?, ?) ON CONFLICT(id) DO NOTHING",
            (conversation, root, now, now))
        # Entries a worker logged but exited before embedding (the thread is a daemon).
        missing = self.db.execute(
            "SELECT e.id FROM entries e LEFT JOIN vectors v ON v.entry_id = e.id "
            "WHERE e.conversation = ? AND v.entry_id IS NULL ORDER BY e.id DESC LIMIT 500",
            (conversation,)).fetchall()
        self.embed_later([r[0] for r in missing])
        return Conversation(self, conversation, session, surface)

    def conversations(self, root: str | None = None, limit: int = 50) -> list[dict]:
        """The latest conversations, for this folder if one is given."""
        sql, args = "SELECT id, root, title, created, active FROM conversations", []
        if root is not None:
            sql, args = sql + " WHERE root = ?", [root]
        rows = self.db.execute(sql + " ORDER BY active DESC LIMIT ?", [*args, limit]).fetchall()
        return [dict(zip(("id", "root", "title", "created", "active"), r)) for r in rows]

    # ---- embeddings, made on a thread so a turn never waits for them ----
    def embed_later(self, entry_ids: list[int]) -> None:
        if self.embedder.url is None or not entry_ids:
            return
        if self._thread is None:
            self._thread = threading.Thread(target=self._embed_jobs, daemon=True)
            self._thread.start()
        for entry_id in entry_ids:
            self._jobs.put(entry_id)

    def _embed_jobs(self) -> None:
        db = _connect(self.path)
        while (entry_id := self._jobs.get()) is not None:
            try:
                row = db.execute("SELECT title, content FROM entries WHERE id = ?",
                                 (entry_id,)).fetchone()
                if row:
                    vector = self.embedder.embed(f"{row[0]}\n{row[1]}")
                    if vector:
                        db.execute("INSERT OR REPLACE INTO vectors VALUES (?, ?)", (entry_id, vector))
            except sqlite3.Error as exc:
                print(f"memory store: could not embed entry {entry_id}: {exc}", file=sys.stderr)
            finally:
                self._jobs.task_done()
        db.close()

    def wait_for_embeddings(self) -> None:
        """For tests and benchmarks: block until the queued embeddings are made."""
        if self._thread is not None:
            self._jobs.join()

    def close(self) -> None:
        if self._thread is not None:
            self._jobs.put(None)
            self._thread.join(timeout=5)
        self.db.close()


class Conversation:
    """One conversation as one session sees it: a harness.Archive."""

    def __init__(self, store: Store, conversation: str, session: str | None, surface: str):
        self.store = store
        self.db = store.db
        self.id = conversation
        self.session = session
        self.surface = surface
        # Turns from other sessions after this one are news to it. A session that has not
        # spoken here yet starts a few exchanges back, so it joins with the latest context.
        mine = self.db.execute(
            "SELECT max(id) FROM entries WHERE conversation = ? AND session IS ?",
            (conversation, session)).fetchone()[0]
        if mine is None:
            seed = self.db.execute(
                "SELECT id FROM entries WHERE conversation = ? AND kind = 'exchange' "
                "ORDER BY id DESC LIMIT 1 OFFSET ?", (conversation, NEWS_SEED)).fetchone()
            mine = seed[0] if seed else 0
        self.seen = mine

    # ---- notes ----
    def notes(self) -> list[str]:
        rows = self.db.execute(
            "SELECT content FROM notes WHERE conversation IS NULL OR conversation = ? ORDER BY id",
            (self.id,)).fetchall()
        return [r[0] for r in rows]

    def add_note(self, note: str, everywhere: bool = False) -> None:
        self.db.execute("INSERT INTO notes (conversation, content, created) VALUES (?, ?, ?)",
                        (None if everywhere else self.id, note.strip(), time.time()))

    # ---- the summary of compacted turns ----
    def summary(self) -> str:
        row = self.db.execute("SELECT content FROM summaries WHERE conversation = ?",
                              (self.id,)).fetchone()
        return row[0] if row else ""

    def set_summary(self, text: str) -> None:
        self.db.execute(
            "INSERT INTO summaries VALUES (?, ?, ?) ON CONFLICT(conversation) DO UPDATE "
            "SET content = excluded.content, updated = excluded.updated",
            (self.id, text, time.time()))

    # ---- the transcript ----
    def log_turn(self, question: str, work: list[tuple[str, str, str]], answer: str) -> None:
        now = time.time()
        ids = []
        with self.db:  # one transaction
            self.db.execute("BEGIN")
            for name, arguments, output in work:
                ids.append(self._add("tool", f"{name} {arguments}", output, now))
            ids.append(self._add("exchange", question, answer, now))
            self.db.execute(
                "UPDATE conversations SET active = ?, title = coalesce(title, ?) WHERE id = ?",
                (now, _cut(question, 80), self.id))
        self.seen = max(self.seen, ids[-1])
        self.store.embed_later(ids)

    def _add(self, kind: str, title: str, content: str, now: float) -> int:
        cursor = self.db.execute(
            "INSERT INTO entries (conversation, session, surface, kind, title, content, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self.id, self.session, self.surface, kind, title, content, now))
        return int(cursor.lastrowid)

    def news(self) -> list[Hit]:
        """Exchanges other sessions of this conversation added since this one last looked."""
        rows = self.db.execute(
            "SELECT id, surface, title, content, created FROM entries WHERE conversation = ? "
            "AND id > ? AND session IS NOT ? AND kind = 'exchange' ORDER BY id",
            (self.id, self.seen, self.session)).fetchall()
        if rows:
            self.seen = rows[-1][0]
        return [Hit(f"[{_age(created)}, on {surface}] You were asked: {_cut(title, 300)}\n"
                    f"You answered: {_cut(content, 900)}", _key(content))
                for _, surface, title, content, created in rows]

    def search(self, query: str, limit: int) -> list[Hit]:
        """The entries and notes of this conversation that best match `query`."""
        match = fts_query(query)
        if not match:
            return []
        try:
            keyword = [("e", r[0]) for r in self.db.execute(
                "SELECT e.id FROM entries_fts JOIN entries e ON e.id = entries_fts.rowid "
                "WHERE entries_fts MATCH ? AND e.conversation = ? "
                "ORDER BY bm25(entries_fts, 2.0, 1.0) LIMIT ?",
                (match, self.id, limit * 3))]
            notes = [("n", r[0]) for r in self.db.execute(
                "SELECT n.id FROM notes_fts JOIN notes n ON n.id = notes_fts.rowid "
                "WHERE notes_fts MATCH ? AND (n.conversation IS NULL OR n.conversation = ?) "
                "ORDER BY bm25(notes_fts) LIMIT ?", (match, self.id, limit))]
        except sqlite3.OperationalError:
            keyword, notes = [], []
        ranked = _fuse(keyword, notes, self._by_meaning(query, limit * 3))[:limit]
        words = match.replace('"', "").split(" OR ")
        return [hit for hit in (self._hit(kind, i, words) for kind, i in ranked) if hit]

    def _by_meaning(self, query: str, limit: int) -> list[tuple[str, int]]:
        embedder = self.store.embedder
        if not embedder.available:
            return []
        rows = self.db.execute(
            "SELECT v.entry_id, v.data FROM vectors v JOIN entries e ON e.id = v.entry_id "
            "WHERE e.conversation = ?", (self.id,)).fetchall()
        if not rows:
            return []
        vector = embedder.embed(QUERY_INSTRUCTION + query, timeout=5.0)
        if vector is None:
            return []
        scored = sorted(_similarities(vector, rows), reverse=True)[:limit]
        return [("e", entry_id) for _, entry_id in scored]

    def _hit(self, kind: str, row_id: int, words: list[str]) -> Hit | None:
        if kind == "n":
            row = self.db.execute("SELECT content FROM notes WHERE id = ?", (row_id,)).fetchone()
            return Hit(f"Note: {row[0]}", row[0]) if row else None
        row = self.db.execute(
            "SELECT kind, surface, title, content, created FROM entries WHERE id = ?",
            (row_id,)).fetchone()
        if not row:
            return None
        entry_kind, surface, title, content, created = row
        if entry_kind == "exchange":
            return Hit(f"[{_age(created)}] You were asked: {_cut(title, 300)}\n"
                       f"You answered: {_cut(content, 900)}", _key(content))
        return Hit(f"[{_age(created)}] {_cut(title, 200)} returned:\n{_around(content, words, 700)}",
                   _key(content))


def _fuse(*rankings: list[tuple[str, int]], k: int = RRF_K) -> list[tuple[str, int]]:
    """Reciprocal rank fusion: merge by rank, since BM25 and cosine are on different scales."""
    scores: dict[tuple[str, int], float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores, key=scores.__getitem__, reverse=True)
