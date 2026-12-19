"""Pick from a list in the terminal: arrows to move, typing to narrow it down.

    one("What should they get?", [Row("full", "everything"), Row("off")])   the row's value, or None
    many("Where?", rows, {"a"})                                             the set of values ticked, or None

None is for Escape. Where keys cannot be read one by one (no terminal, TERM=dumb, an old Windows
console) the rows are numbered and the number is typed.
"""

import codecs
import os
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

try:
    import select
    import termios
    import tty
except ImportError:  # Windows
    termios = None

KEYS = {"\x1b[A": "up", "\x1bOA": "up", "\x1b[B": "down", "\x1bOB": "down", "\x1b[5~": "pageup", "\x1b[6~": "pagedown",
        "\x1b[H": "home", "\x1bOH": "home", "\x1b[F": "end", "\x1bOF": "end", "\r": "enter", "\n": "enter", "\x7f": "back", "\b": "back",
        "\x1b": "escape", "\x10": "up", "\x0e": "down"}
WINDOWS_KEYS = {"H": "up", "P": "down", "I": "pageup", "Q": "pagedown", "G": "home", "O": "end"}


@dataclass(frozen=True)
class Row:
    label: str
    note: str = ""
    value: Any = None  # the label when left out
    group: str = ""  # a heading over the rows that share it

    @property
    def what(self):
        return self.label if self.value is None else self.value


class Menu:
    """What is shown and what a key does to it, without a terminal."""

    def __init__(self, title: str, rows: list[Row], ticked: set | None = None, at: Any = None):
        self.title, self.rows, self.many = title, rows, ticked is not None
        self.ticked = set(ticked or ())
        self.typed = self.hint = ""
        self.asked = bool(self.ticked)  # Enter with nothing ticked is asked about once
        self.at = next((i for i, r in enumerate(rows) if r.what == at), 0)
        self.page = 10

    def seen(self) -> list[Row]:
        words = self.typed.lower().split()
        return [r for r in self.rows if all(w in f"{r.label} {r.note} {r.group}".lower() for w in words)]

    def press(self, key: str) -> bool:
        """True when it is settled."""
        rows, self.hint = self.seen(), ""
        step = {"up": -1, "down": 1, "pageup": -self.page, "pagedown": self.page, "home": -len(rows), "end": len(rows)}.get(key)
        if key == "enter":
            if self.many and not self.ticked and not self.asked:
                self.asked, self.hint = True, "Nothing is ticked: Space ticks the marked one. Enter again goes on without any."
                return False
            return bool(rows) or self.many
        if step is not None:
            if rows:
                to = self.at + step
                self.at = to % len(rows) if abs(step) == 1 else max(0, min(to, len(rows) - 1))
        elif key == " " and self.many:
            if rows:
                self.ticked ^= {rows[self.at].what}
                self.asked = True
        elif key == "back":
            self.typed, self.at = self.typed[:-1], 0
        elif len(key) == 1 and key.isprintable() and (key != " " or self.typed):
            self.typed, self.at = self.typed + key, 0
        return False

    def lines(self, height: int) -> list[str]:
        rows, body, mark = self.seen(), [], 0
        group = ""
        for i, r in enumerate(rows):
            if r.group != group:
                group = r.group
                body.append(f"  \x1b[1m{clean(group)}\x1b[0m")
            if i == self.at:
                mark = len(body)
            tick = ("\x1b[32m[x]\x1b[0m " if r.what in self.ticked else "[ ] ") if self.many else ""
            label = f"\x1b[7m {clean(r.label)} \x1b[0m" if i == self.at else f" {clean(r.label)} "
            body.append(f"  {'>' if i == self.at else ' '} {tick}{label}" + (f" \x1b[2m{clean(r.note)}\x1b[0m" if r.note else ""))
        room = max(3, height - 5)
        self.page = max(1, room - 1)
        if len(body) > room:
            first = max(0, min(mark - room // 2, len(body) - room))
            more = len(body) - first - room
            body = body[first:first + room]
            if more:
                body.append(f"    \x1b[2m… {more} more below\x1b[0m")
        if not rows:
            body = ["    \x1b[2mnothing matches\x1b[0m"]
        keys = "↑↓ move · Space ticks · Enter when done · " if self.many else "↑↓ move · Enter picks · "
        foot = self.hint or keys + (f"searching: {clean(self.typed)}" if self.typed else "type to search · Esc leaves it as it is")
        return [self.title, *body, f"  \x1b[2m{foot}\x1b[0m"]


def clean(text: str) -> str:
    """Names are other people's: nothing in them may steer the terminal."""
    return "".join(c if c.isprintable() else " " for c in text)


def _windows_ansi() -> bool:
    try:
        import ctypes
        kernel, mode = ctypes.windll.kernel32, ctypes.c_uint32()
        out = kernel.GetStdHandle(-11)
        return bool(kernel.GetConsoleMode(out, ctypes.byref(mode)) and kernel.SetConsoleMode(out, mode.value | 4))
    except (AttributeError, OSError):
        return False


def able() -> bool:
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("TERM") == "dumb":
        return False
    return termios is not None or (os.name == "nt" and _windows_ansi())


@contextmanager
def _keys() -> Iterator[Iterator[str]]:
    if termios is None:
        yield _windows_keys()
        return
    fd = sys.stdin.fileno()
    before = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)  # Ctrl-C still interrupts
        yield _unix_keys(fd)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, before)


def _unix_keys(fd: int) -> Iterator[str]:
    decode = codecs.getincrementaldecoder("utf-8")("ignore").decode
    while True:
        got = os.read(fd, 1024)
        if not got:
            raise EOFError
        text = decode(got)
        while text.endswith(("\x1b", "\x1b[", "\x1bO")) and select.select([fd], [], [], 0.05)[0]:  # the rest of a key
            text += decode(os.read(fd, 1024))
        yield from split(text)


def split(text: str) -> Iterator[str]:
    """The keys in what was read at once."""
    while text:
        if text[0] == "\x1b" and text[1:2] in ("[", "O"):
            end = next((i for i in range(2, len(text)) if "@" <= text[i] <= "~"), len(text) - 1) + 1
        else:
            end = 1
        key, text = text[:end], text[end:]
        if len(key) == 1 or key in KEYS:
            yield KEYS.get(key, key)


def _windows_keys() -> Iterator[str]:
    import msvcrt
    while True:
        key = msvcrt.getwch()
        if key == "\x03":
            raise KeyboardInterrupt
        if key in ("\x00", "\xe0"):
            if known := WINDOWS_KEYS.get(msvcrt.getwch()):
                yield known
        else:
            yield KEYS.get(key, key)


def _run(menu: Menu) -> bool:
    """Show it until it is settled: False when it was left with Escape."""
    out, drawn = sys.stdout, 0

    def draw(lines: list[str]) -> int:
        out.write((f"\x1b[{drawn}A" if drawn else "") + "\r\x1b[J" + "".join(f"{line}\r\n" for line in lines))
        out.flush()
        return len(lines)

    with _keys() as keys:
        out.write("\x1b[?25l\x1b[?7l")  # no cursor, and long lines are cut rather than wrapped
        try:
            drawn = draw(menu.lines(shutil.get_terminal_size().lines))
            for key in keys:
                done = key == "escape" or menu.press(key)
                if done:
                    return key != "escape"
                drawn = draw(menu.lines(shutil.get_terminal_size().lines))
            return False
        finally:
            draw([])
            out.write("\x1b[?7h\x1b[?25h")
            out.flush()


def one(title: str, rows: list[Row], at: Any = None) -> Any:
    if not able():
        return _typed(title, rows, None, at)
    menu = Menu(title, rows, at=at)
    if not _run(menu):
        return None
    found = menu.seen()[menu.at]
    print(f"{title} {clean(found.label)}")
    return found.what


def many(title: str, rows: list[Row], ticked: set) -> set | None:
    if not able():
        return _typed(title, rows, ticked, None)
    menu = Menu(title, rows, ticked)
    return menu.ticked if _run(menu) else None


def _typed(title: str, rows: list[Row], ticked: set | None, at: Any) -> Any:
    print(title)
    group = ""
    for i, r in enumerate(rows, 1):
        if r.group != group:
            group = r.group
            print(f"  {clean(group)}")
        mark = "" if ticked is None else "[x] " if r.what in ticked else "[ ] "
        print(f"    {i:>3}  {mark}{clean(r.label)}" + (f"  {clean(r.note)}" if r.note else ""))
    now = next((i for i, r in enumerate(rows, 1) if r.what == at), 0)
    while True:
        said = input("  Numbers to tick or untick, with spaces between (Enter: leave it so): " if ticked is not None
                     else f"  Which number?{f' [{now}]' if now else ''} ").replace(",", " ").split()
        if any(not (s.isascii() and s.isdigit() and 0 < int(s) <= len(rows)) for s in said):
            continue
        if ticked is not None:
            return set(ticked) ^ {rows[int(s) - 1].what for s in said}
        if len(said) == 1 or (not said and now):
            return rows[int(said[0] if said else now) - 1].what
