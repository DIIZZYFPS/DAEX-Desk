"""The projects the agent may open: folders the user named on this machine.

A conversation is not tied to a folder. It starts with none (the agent talks, recalls and
takes notes) and opens one of these when the talk turns to it, by the user's choice or the
agent's own `open_project`. A device that
may chat can only switch between the folders listed here. Any other folder is opened from this
machine: by its path, or by the agent once you approve it here. It is then on the list.

The list lives in ~/.config/daex/projects.json, next to the devices and the approvals policy,
and the folder chosen in the TUI's setup (config.json's `root`) is always on it.

    {"projects": [{"name": "daex-desk", "root": "/home/me/Projects/DAEX-Desk"}]}
"""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Project:
    name: str
    root: str


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "daex"


def projects_file() -> Path:
    return config_dir() / "projects.json"


def name_for(root: str | Path) -> str:
    """A short name to call a folder by: its own name, lower case, without spaces."""
    return re.sub(r"[^a-z0-9._-]+", "-", Path(root).name.lower()).strip("-") or "project"


def load(path: Path | None = None) -> list[Project]:
    """The projects, read fresh each time (setup and the CLI change them while sessions run).
    Folders that are gone are left out; the setup's folder comes first if it is not listed."""
    path = path or projects_file()
    try:
        saved = json.loads(path.read_text(encoding="utf-8")).get("projects") or []
    except (OSError, ValueError, AttributeError):
        saved = []
    out: list[Project] = []
    for p in saved:
        if isinstance(p, dict) and p.get("root"):
            root = str(Path(str(p["root"])).expanduser().resolve())
            out.append(Project(str(p.get("name") or name_for(root)), root))
    try:
        setup_root = json.loads((path.parent / "config.json").read_text(encoding="utf-8")).get("root")
    except (OSError, ValueError, AttributeError):
        setup_root = None
    if setup_root and not any(_same(p.root, setup_root) for p in out):
        root = str(Path(setup_root).expanduser().resolve())
        out.insert(0, Project(_unique(name_for(root), out), root))
    return [p for p in out if Path(p.root).is_dir()]


def find(name_or_root: str, projects: list[Project] | None = None) -> Project | None:
    """A project by its name, or by its folder."""
    projects = load() if projects is None else projects
    wanted = name_or_root.strip()
    for p in projects:
        if p.name.lower() == wanted.lower():
            return p
    for p in projects:
        if _same(p.root, wanted):
            return p
    return None


def add(root: str | Path, name: str | None = None, path: Path | None = None) -> Project:
    """List a folder as a project (again: the same folder keeps its entry, renamed if asked)."""
    path = path or projects_file()
    folder = Path(root).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder")
    saved = _saved(path)
    kept = [p for p in saved if not _same(p["root"], str(folder))]
    others = [Project(str(p.get("name") or name_for(p["root"])), p["root"]) for p in kept]
    wanted = name.strip() if name else None
    if wanted and any(p.name.lower() == wanted.lower() for p in others):
        raise ValueError(f"there is already a project called {wanted}")
    project = Project(wanted or _unique(name_for(folder), others), str(folder))
    _write(path, kept + [{"name": project.name, "root": project.root}])
    return project


def is_home(folder: str | Path, above: bool = False) -> bool:
    """The user's home folder (opened only when they say they trust it), or with `above` one that holds it."""
    folder, home = Path(folder).expanduser().resolve(), Path.home().resolve()
    return folder != home and home.is_relative_to(folder) if above else folder == home


def remove(name: str, path: Path | None = None) -> bool:
    path = path or projects_file()
    saved = _saved(path)
    kept = [p for p in saved if str(p.get("name") or name_for(p["root"])).lower() != name.lower()]
    if len(kept) == len(saved):
        return False
    _write(path, kept)
    return True


def _saved(path: Path) -> list[dict]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8")).get("projects") or []
    except (OSError, ValueError, AttributeError):
        return []
    return [p for p in saved if isinstance(p, dict) and p.get("root")]


def _write(path: Path, projects: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"projects": projects}, indent=1) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def _same(a: str, b: str) -> bool:
    try:
        return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()
    except OSError:
        return a == b


def _unique(name: str, others: list[Project]) -> str:
    taken = {p.name.lower() for p in others}
    if name.lower() not in taken:
        return name
    n = 2
    while f"{name}-{n}" in taken:
        n += 1
    return f"{name}-{n}"
