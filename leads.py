"""What a lead remembers of a project: what its team built, and what it decided and why (ADR-0002,
section 7).

One file per lead, in the project's .daex/leads/, which git does not see. It outlives the
conversations: a lead of the same name starts with it in any later chat. An entry names the files
it is about, with what they held at the time, so that one whose files have changed since says so
when it is read. Nothing here asks a model anything.
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

KEEP = 300  # entries of one lead; the oldest go first
ENTRY_CHARS = 600
DIGEST_CHARS = 4_000  # of it in a lead's prompt: the latest
FILES = 40  # of one entry
MOST_BYTES = 5_000_000  # a larger file is known by its size and time
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,29}")
TAKEN = {"icarus", "user", "lead", "all"}


def name_for(text: str) -> str:
    """A lead's name from what somebody called it. Raises ValueError if nothing is left of it."""
    name = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:30].strip("-")
    if not NAME.fullmatch(name) or name in TAKEN:
        raise ValueError("a lead needs a name for what it looks after, such as backend or docs")
    return name


def _file(root: Path, name: str) -> Path:
    return Path(root) / ".daex/leads" / f"{name_for(name)}.json"


def names(root: Path) -> list[str]:
    folder = Path(root) / ".daex/leads"
    return sorted(p.stem for p in folder.glob("*.json") if NAME.fullmatch(p.stem)) if folder.is_dir() else []


def entries(root: Path, name: str) -> list[dict]:
    try:
        saved = json.loads(_file(root, name).read_text(encoding="utf-8"))["entries"]
        return [e for e in saved if isinstance(e, dict) and isinstance(e.get("text"), str)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _mark(root: Path, path: str) -> str:
    """What a file holds, in short; "" if there is none, or it is not the project's."""
    file = (Path(root) / path).resolve()
    try:
        if not file.is_relative_to(Path(root).resolve()) or not file.is_file():
            return ""
        stat = file.stat()
        return f"{stat.st_size}:{stat.st_mtime_ns}" if stat.st_size > MOST_BYTES else hashlib.sha256(file.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def remember(root: Path, name: str, text: str, files: list[str] = (), kind: str = "noted") -> None:
    """`kind`: noted by the lead itself, or landed, which DAEX adds when work of its team comes in."""
    text = str(text).strip()
    text = text if len(text) <= ENTRY_CHARS else text[:ENTRY_CHARS - 1] + "…"
    entry = {"at": time.strftime("%Y-%m-%d"), "kind": kind, "text": text,
             "files": {str(f): _mark(root, str(f)) for f in list(files)[:FILES]}}
    file = _file(root, name)
    file.parent.mkdir(parents=True, exist_ok=True)
    kept = [e for e in entries(root, name) if (e["text"], e.get("kind")) != (text, kind)]
    tmp = file.with_name(f".{file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"entries": [*kept, entry][-KEEP:]}, indent=1) + "\n", encoding="utf-8")
    tmp.replace(file)


def line(root: Path, entry: dict) -> str:
    """An entry as it is read: with its files, and whether they are still as they were."""
    files = entry.get("files") if isinstance(entry.get("files"), dict) else {}
    said = []
    for path, then in list(files.items())[:8]:
        now = _mark(root, path)
        said.append(path + ("" if now == then or not then else " (gone)" if not now else " (changed since)"))
    more = f" and {len(files) - 8} more" if len(files) > 8 else ""
    return f"- {entry.get('at', '')} {entry.get('kind', 'noted')}: {entry['text']}" + (f" [{', '.join(said)}{more}]" if said else "")


def digest(root: Path, name: str) -> str:
    """The latest of what it knows, for its prompt; the oldest of those first."""
    out, size = [], 0
    for entry in reversed(entries(root, name)):
        text = line(root, entry)
        if size + len(text) > DIGEST_CHARS:
            break
        out.append(text)
        size += len(text) + 1
    return "\n".join(reversed(out))


def look_up(root: Path, query: str, most: int = 8) -> str:
    """The entries of every lead on the project that share the most words with `query`."""
    words = {w for w in re.findall(r"[\w./-]{3,}", str(query).lower())}
    found = []
    for name in names(root):
        for i, entry in enumerate(entries(root, name)):
            text = f"{name} {entry['text']} {' '.join(entry.get('files') or {})}".lower()
            score = sum(w in text for w in words)
            if score:
                found.append((score, i, name, entry))
    if not found:
        known = ", ".join(names(root))
        return "Nothing about that" + (f" (leads here: {known})." if known else ": no lead has worked on this project yet.")
    found.sort(key=lambda f: (f[0], f[1]), reverse=True)
    return "\n".join(f"{name} {line(root, entry)[2:]}" for _, _, name, entry in found[:most])
