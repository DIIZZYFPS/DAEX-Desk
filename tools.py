"""Starter tools.

The read-only tools run without approval, so every path they take stays inside the
project folder. The others change things: `write_file` and `edit_file` (risk "write", inside
the folder) and `run_command` (risk "execute"). The agent's Agent.approve gates them
(gate.py); the experiments' run_command asks on its own through `approve`.

Each read-only tool takes `offset`, the characters of its output to skip. read_file
returns pages and says where the next one starts; when another tool's output is cut,
`harness.truncate` tells the model the exact offset that shows the rest.
"""

import fnmatch
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from harness import PAGE_MARK, Tool
from sandbox import CACHES, private_places

SKIP_DIRS = {".git", ".daex", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
MAX_SEARCH_FILE_BYTES = 2_000_000
SEARCH_SECONDS = 30  # a home folder, or a slow disk, could take many minutes: it says where it stopped
# read_file pages its own output instead of being cut by harness.truncate. 8,000 was the
# cheapest page size for reading whole documents (experiments/doc_read.py).
READ_PAGE_CHARS = 8_000
OFFSET = {"type": "integer", "description": "Characters of the output to skip"}


def ask_user(command: str) -> bool:
    return input(f"run `{command}`? [y/N] ").strip().lower() == "y"


class OutsideRoot(ValueError):
    pass


def _resolve(root: Path, path: str) -> Path:
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        raise OutsideRoot(f"{path} is outside the project folder")
    return target


@dataclass(frozen=True)
class Closed:
    """What the tools that ask nobody keep out of, when the folder holds it, as a home folder does:
    where keys and sign-ins are kept, and caches, which are only passed over when searching."""
    private: tuple[Path, ...] = ()
    caches: tuple[Path, ...] = ()
    root: Path = Path()
    guard: Callable[[str], bool] | None = None  # says which other files, by their path from the root, are closed

    @classmethod
    def under(cls, root: Path, guard: Callable[[str], bool] | None = None) -> "Closed":
        def inside(places) -> tuple[Path, ...]:
            return tuple(r for p in places if (r := p.resolve()) != root and r.is_relative_to(root))
        return cls(inside(private_places()), inside([*(Path.home() / c for c in CACHES), Path.home() / "Library/Caches"]), root, guard)

    def holds(self, target: Path) -> bool:
        return any(target.is_relative_to(p) for p in self.private) or bool(
            self.guard and target.is_relative_to(self.root) and self.guard(target.relative_to(self.root).as_posix()))

    def passes(self, folder: Path) -> bool:
        return folder in self.caches or self.holds(folder)


def _open(root: Path, closed: Closed, path: str) -> Path:
    """Where a path leads, for the tools that read without asking."""
    target = _resolve(root, path)
    if closed.holds(target):
        raise OutsideRoot(f"{path} is where keys or sign-ins are kept, which is closed to you. Do without it, or ask the user")
    return target


def _page(text: str, offset: int) -> str:
    return text[max(0, offset) :]


def _walk(root: Path, start: Path, closed: Closed, stopped: list[str]) -> Iterator[Path]:
    """Files under `start`, sorted, skipping caches, links that leave the root, and what is no plain
    file (reading a pipe never ends). Out of time, it leaves a note of that in `stopped`."""
    until = time.monotonic() + SEARCH_SECONDS
    for folder, dirs, files in os.walk(start):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not closed.passes(Path(folder, d))]
        # in a home folder, programs' own folders (.local, .config) come after the user's
        dirs.sort(key=lambda d: (bool(closed.private) and d.startswith("."), d))
        for name in sorted(files):
            if time.monotonic() > until:
                stopped.append(f"\n(stopped after {SEARCH_SECONDS} s, at {Path(folder, name).relative_to(root)}: "
                               "there is more. Give a smaller folder as path.)")
                return
            path = Path(folder, name)
            target = path.resolve()
            if target.is_relative_to(root) and not closed.holds(target) and path.is_file():
                yield path


def _is_binary(path: Path) -> bool:
    with path.open("rb") as file:
        return b"\0" in file.read(1024)


def read_file_tool(root: Path, page: int | Callable[[], int] = READ_PAGE_CHARS,
                   guard: Callable[[str], bool] | None = None) -> Tool:
    """`page` may be a function, for a page that follows the budget (harness.page_chars)."""
    root = root.resolve()
    closed = Closed.under(root, guard)
    page_size = page if callable(page) else (lambda: page)

    def read_file(path: str, offset: int = 0) -> str:
        size = page_size()
        target = _open(root, closed, path)
        if target.exists() and not target.is_file():
            return f"Error: {path} is {'a folder: use list_dir' if target.is_dir() else 'not a plain file'}"
        text = target.read_text(encoding="utf-8", errors="replace")
        offset = max(0, offset)
        end = min(len(text), offset + size)
        if end >= len(text):
            footer = f"{PAGE_MARK} {offset}-{end} of {len(text)}; end of file]"
        else:
            footer = (
                f"{PAGE_MARK} {offset}-{end} of {len(text)}. You have NOT seen the rest: "
                f"read_file with offset={end} for the next page.]"
            )
        return f"{text[offset:end]}\n{footer}"

    return Tool(
        "read_file",
        "Read a text file, one page per call. Paths are relative to the project folder.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "description": "Characters to skip"},
            },
            "required": ["path"],
        },
        read_file,
        paged=True,
    )


def list_dir_tool(root: Path, guard: Callable[[str], bool] | None = None) -> Tool:
    root = root.resolve()
    closed = Closed.under(root, guard)

    def list_dir(path: str = ".", depth: int = 1, offset: int = 0) -> str:
        start = _open(root, closed, path)
        if not start.is_dir():
            return f"Error: {path} is not a folder"
        depth = max(1, min(depth, 5))
        lines: list[str] = []

        def visit(folder: Path, level: int) -> None:
            try:
                entries = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name))
            except PermissionError:
                lines.append(f"{'  ' * level}[no permission]")
                return
            for entry in entries:
                indent = "  " * level
                if entry.is_symlink():
                    # Shown, never followed: a link can loop back up or leave the project.
                    lines.append(f"{indent}{entry.name} -> {os.readlink(entry)}")
                    continue
                if closed.holds(entry):
                    lines.append(f"{indent}{entry.name} [closed: keys or sign-ins]")
                    continue
                if entry.is_dir():
                    if entry.name in SKIP_DIRS:
                        lines.append(f"{indent}{entry.name}/ [skipped]")
                        continue
                    lines.append(f"{indent}{entry.name}/")
                    if level + 1 < depth:
                        visit(entry, level + 1)
                else:
                    try:
                        size = entry.stat().st_size
                    except OSError:
                        size = 0
                    lines.append(f"{indent}{entry.name} ({size} bytes)")

        visit(start, 0)
        return _page("\n".join(lines) or "(empty folder)", offset)

    return Tool(
        "list_dir",
        "List a folder in the project, with file sizes. depth 1 lists only its entries; "
        "up to 5 goes into subfolders.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Folder, relative to the project. Default ."},
                "depth": {"type": "integer", "description": "Levels to show, 1-5. Default 1"},
                "offset": OFFSET,
            },
        },
        list_dir,
    )


def find_files_tool(root: Path, guard: Callable[[str], bool] | None = None) -> Tool:
    root = root.resolve()
    closed = Closed.under(root, guard)

    def find_files(pattern: str, path: str = ".", offset: int = 0) -> str:
        start = _open(root, closed, path)
        if not start.is_dir():
            return f"Error: {path} is not a folder"
        stopped: list[str] = []
        # A pattern with a slash matches the path from the project folder, otherwise the name.
        found = [
            str(file.relative_to(root))
            for file in _walk(root, start, closed, stopped)
            if fnmatch.fnmatch(str(file.relative_to(root)) if "/" in pattern else file.name, pattern)
        ]
        if not found:
            return f"No files match {pattern!r}" + "".join(stopped)
        return _page(f"{len(found)} files\n" + "\n".join(found) + "".join(stopped), offset)

    return Tool(
        "find_files",
        "Find files by name. Patterns use * and ?, like *.py or test_*; a pattern with "
        "a / matches the path from the project folder, like src/*/config.*",
        {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string", "description": "Folder to search in. Default ."},
                "offset": OFFSET,
            },
            "required": ["pattern"],
        },
        find_files,
    )


def search_tool(root: Path, guard: Callable[[str], bool] | None = None) -> Tool:
    root = root.resolve()
    closed = Closed.under(root, guard)

    def search(
        pattern: str,
        path: str = ".",
        files: str = "",
        ignore_case: bool = False,
        offset: int = 0,
    ) -> str:
        try:
            regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as exc:
            return f"Error: bad pattern: {exc}"
        start, stopped = _open(root, closed, path), []
        targets = [start] if start.is_file() else _walk(root, start, closed, stopped)
        lines: list[str] = []
        for file in targets:
            if files and not fnmatch.fnmatch(file.name, files):
                continue
            try:
                if file.stat().st_size > MAX_SEARCH_FILE_BYTES or _is_binary(file):
                    continue
                text = file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            name = file.relative_to(root).as_posix()
            # The character offset of each line lets read_file open the file right there.
            position = 0
            for number, line in enumerate(text.splitlines(keepends=True), 1):
                if regex.search(line):
                    lines.append(f"{name}:{number} (offset {position}): {line.rstrip()[:300]}")
                position += len(line)
        if not lines:
            return f"No matches for {pattern!r}" + "".join(stopped)
        return _page(f"{len(lines)} matches\n" + "\n".join(lines) + "".join(stopped), offset)

    return Tool(
        "search",
        "Search file contents with a regular expression (Python syntax). Each match shows "
        "file:line and the offset to pass to read_file to open the file at that line.",
        {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string", "description": "File or folder to search. Default ."},
                "files": {"type": "string", "description": "Only file names like this, e.g. *.py"},
                "ignore_case": {"type": "boolean"},
                "offset": OFFSET,
            },
            "required": ["pattern"],
        },
        search,
    )


def read_only_tools(root: Path, page: int | Callable[[], int] = READ_PAGE_CHARS,
                    guard: Callable[[str], bool] | None = None) -> list[Tool]:
    """Everything the agent may use without asking: nothing here changes the disk. `guard` closes more files to it."""
    return [read_file_tool(root, page, guard), list_dir_tool(root, guard), find_files_tool(root, guard), search_tool(root, guard)]


def run_command_tool(root: Path, approve: Callable[[str], bool] | None = ask_user,
                     timeout: int = 30, box=None) -> Tool:
    """`approve` asks on the terminal (the experiments); None leaves it to Agent.approve. `box`
    (agent_stdio.Boxed) runs what nobody looked at in a sandbox."""
    def run_command(command: str, outside: bool = False) -> str:
        if approve is not None and not approve(command):
            return "Error: the user did not approve this command"
        try:
            how = box.how(command) if box else {"args": command, "shell": True}
            no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
            done = subprocess.run(**how, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, stdin=subprocess.DEVNULL, **no_window)
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or "") + (exc.stderr or "")
            out = out.decode(errors="replace") if isinstance(out, bytes) else out
            return f"timed out after {timeout}s\n{out}"
        out = f"exit {done.returncode}\n{done.stdout}{done.stderr}"
        return out + (box.note(out) if box and done.returncode else "")

    return Tool(
        "run_command",
        "Run a shell command in the project folder. The user must approve it." if box is None else
        "Run a shell command in the project folder. It may run in a sandbox: writing only in the folder and /tmp, no internet.",
        {"type": "object", "properties": {"command": {"type": "string"}, **({} if box is None else {"outside": {
            "type": "boolean", "description": "true only if it needs the internet, or to write outside the folder: the user is asked"}})},
         "required": ["command"]},
        run_command,
        risk="execute",
    )


def write_file_tool(root: Path) -> Tool:
    root = root.resolve()

    def write_file(path: str, content: str) -> str:
        target = _resolve(root, path)
        existed = target.exists()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"{'Replaced' if existed else 'Created'} {path} ({len(content):,} chars)."

    return Tool(
        "write_file",
        "Create a file, or replace a whole file, inside the project folder. The user must "
        "approve it. To change part of a file use edit_file.",
        {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
         "required": ["path", "content"]},
        write_file,
        risk="write",
    )


def edit_file_tool(root: Path) -> Tool:
    root = root.resolve()

    def edit_file(path: str, old: str, new: str) -> str:
        target = _resolve(root, path)
        text = target.read_text(encoding="utf-8")
        count = text.count(old) if old else 0
        if count != 1:
            return (f"Error: the text to replace appears {count} times in {path}; it must appear "
                    "exactly once. Read the file and include more of the surrounding text.")
        target.write_text(text.replace(old, new, 1), encoding="utf-8")
        return f"Edited {path}."

    return Tool(
        "edit_file",
        "Replace one exact piece of text in a file inside the project folder. `old` must appear "
        "exactly once. The user must approve it.",
        {"type": "object", "properties": {"path": {"type": "string"}, "old": {"type": "string"},
                                          "new": {"type": "string"}},
         "required": ["path", "old", "new"]},
        edit_file,
        risk="write",
    )


HANDS = ("read", "write", "run")  # what the agent may be given: see agent_tools


def agent_tools(root: Path, hands: set[str], page: int | Callable[[], int] = READ_PAGE_CHARS, box=None,
                guard: Callable[[str], bool] | None = None) -> list[Tool]:
    """The agent's tools for the hands the user gave it: reading always, then writing files
    and running commands, both gated."""
    tools = read_only_tools(root, page, guard)
    if "write" in hands:
        tools += [write_file_tool(root), edit_file_tool(root)]
    if "run" in hands:
        tools.append(run_command_tool(root, approve=None, box=box))
    return tools
