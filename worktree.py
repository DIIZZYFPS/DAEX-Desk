"""A worker's own copy of a project: a git worktree on a branch of its own (ADR-0002).

It lives in the project's .daex/worktrees/, which .git/info/exclude hides from git. Each turn
that changed something is committed to the worker's branch; `land` brings the branch into the
one the project has checked out, and only when asked. Nothing is ever pushed.

A folder that is not under git, or has no commit yet, gets a plain copy there instead, and
landing copies back the files that changed. The folder itself is never made a repository.
"""

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from tools import Closed, SKIP_DIRS


class WorktreeError(RuntimeError):
    pass


@dataclass
class Worktree:
    path: Path  # the top of the copy
    cwd: Path  # the project's folder in it: below `path` when the project is a part of a repository
    branch: str
    uncommitted: int = 0  # changes in the project when it was made, which the copy does not have
    plain: bool = False  # a copy of a folder that git does not keep


def _git(cwd: Path, *args: str) -> tuple[int, str]:
    no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, **no_window)
    except FileNotFoundError:
        raise WorktreeError("git is not installed: DAEX uses it to keep track of what an agent changes") from None
    # warnings are only of interest when it failed: they would be taken for the answer
    return done.returncode, (done.stdout + (done.stderr if done.returncode else "")).strip()


def _as(name: str) -> tuple[str, ...]:
    """Commits carry the agent's name, so they are not taken for the user's, and are not signed."""
    return ("-c", f"user.name={name} (DAEX)", "-c", "user.email=daex@localhost", "-c", "commit.gpgsign=false")


def create(project: Path, name: str, copy_mb: int = 0) -> Worktree:
    """A git worktree where there is a commit to start from; else a plain copy of the folder, of
    at most `copy_mb` megabytes (0: any size)."""
    code, top = _git(project, "rev-parse", "--show-toplevel")
    prefix = "" if code else _git(project, "rev-parse", "--show-prefix")[1]
    path, branch = project / ".daex/worktrees" / name, f"daex/{name}"
    if code or _git(project, "cat-file", "-e", f"HEAD:{prefix}")[0]:  # no repository, no commit, or not in it
        return _copy(project, path, branch, copy_mb)
    hide(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    code, out = _git(project, "worktree", "add", "-q", "-b", branch, str(path), "HEAD")
    if code:
        raise WorktreeError(f"git could not make the agent's copy: {out[:300]}")
    return Worktree(path, path / prefix, branch,
                    uncommitted=len(_git(project, "status", "--porcelain")[1].splitlines()))


# ---- a folder git does not keep: a plain copy, with a repository of its own to tell what changed ----
BASE = "refs/daex/base"  # in that repository: the folder as it was copied, or last landed
LEFT_OUT = SKIP_DIRS  # made again by tools, or other repositories' insides


def _is_copy(path: Path) -> bool:
    return not _git(path, "rev-parse", "--verify", "-q", BASE)[0]


def _copy(project: Path, path: Path, branch: str, copy_mb: int) -> Worktree:
    files, size, closed = [], 0, Closed.under(project.resolve())  # keys stay out of the copy of a home folder
    for folder, dirs, names in os.walk(project):
        links = [d for d in dirs if (Path(folder) / d).is_symlink()]
        dirs[:] = [d for d in dirs if d not in LEFT_OUT and d not in links and not closed.passes((Path(folder) / d).resolve())]
        for name in [*names, *links]:
            file = Path(folder) / name
            if name in LEFT_OUT or closed.holds(file.resolve()) or not (file.is_symlink() or file.is_file()):
                continue  # a socket and the like
            files.append(file)
            size += file.lstat().st_size
            if copy_mb and size > copy_mb * 10**6:
                raise WorktreeError(
                    f"{project.name} is not under git, so the agent needs a plain copy of it, and it is larger than "
                    f"{copy_mb} MB. Open a smaller folder, put it under git, or raise the limit: "
                    "daex config set workers.copyMB N (0: no limit)")
    path.mkdir(parents=True)
    try:
        (project / ".daex/.gitignore").write_text("*\n")  # should it come under git later
        for file in files:
            to = path / file.relative_to(project)
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, to, follow_symlinks=False)
        code, out = _git(path, "init", "-q")
        if not code:
            # bytes as they are, and none of the user's hooks: this repository is only a measure
            (path / ".git/info").mkdir(exist_ok=True)
            (path / ".git/info/attributes").write_text("* -text -filter -ident -working-tree-encoding\n")
            for command in (["config", "core.autocrlf", "false"], ["config", "core.hooksPath", os.devnull],
                            ["checkout", "-q", "-b", branch], ["add", "-A"],
                            [*_as("DAEX"), "commit", "-q", "--allow-empty", "-m", "the folder as it was"],
                            ["update-ref", BASE, "HEAD"]):
                code, out = _git(path, *command)
                if code:
                    break
        if code:
            raise WorktreeError(f"git could not keep track of the agent's copy: {out[:300]}")
    except BaseException:
        shutil.rmtree(path, ignore_errors=True)
        raise
    return Worktree(path, path, branch, plain=True)


def _state(file: Path) -> bytes | None:
    """What is there: a file's bytes, a link's target, None for nothing."""
    if file.is_symlink():
        return b"link:" + os.fsencode(os.readlink(file))
    if file.is_dir():
        return b"folder:"
    return b"file:" + file.read_bytes() if file.exists() else None


def _state_at(path: Path, ref: str, name: str) -> bytes | None:
    entry = _git(path, "ls-tree", ref, "--", f":(literal){name}")[1]
    if not entry:
        return None
    no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    blob = subprocess.run(["git", "-C", str(path), "cat-file", "blob", entry.split()[2]], capture_output=True, **no_window).stdout
    return (b"link:" if entry.startswith("120000") else b"file:") + blob


def _land_copy(project: Path, path: Path) -> str:
    """Bring what changed back into the folder: all of it or, if the user changed any of those
    files meanwhile, none. Returns why not, or ""."""
    names = [n for n in _git(path, "diff", "--name-only", "--no-renames", "-z", BASE, "HEAD")[1].split("\0") if n]
    todo, theirs = [], []
    for name in names:
        now = _state(project / name)
        if now == _state_at(path, "HEAD", name):
            continue  # the same change was made there
        (todo if now == _state_at(path, BASE, name) else theirs).append(name)
    if theirs:
        return f"Not landed: {', '.join(theirs[:3])} changed in your folder meanwhile. The work is still in {path}."
    aside = path.parent / f"{path.name}.before"  # what is replaced, until all of it is done
    done: list[str] = []
    try:
        for name in todo:
            if os.path.lexists(project / name):
                (aside / name).parent.mkdir(parents=True, exist_ok=True)
                os.replace(project / name, aside / name)
            done.append(name)
        for name in todo:
            if os.path.lexists(path / name):
                (project / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path / name, project / name, follow_symlinks=False)
    except OSError as exc:
        for name in done:
            (project / name).unlink(missing_ok=True)
            if os.path.lexists(aside / name):
                os.replace(aside / name, project / name)
        return f"Not landed: {exc}. Your folder is as it was, and the work is still in {path}."
    finally:
        shutil.rmtree(aside, ignore_errors=True)
    _git(path, "update-ref", BASE, "HEAD")
    return ""


def hide(project: Path) -> None:
    """Keep .daex out of what git shows of the project, if git keeps it."""
    code, exclude = _git(project, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
    if not code:
        _exclude(Path(exclude))


def _exclude(file: Path) -> None:
    have = file.read_text(encoding="utf-8") if file.exists() else ""
    if ".daex/" not in have.splitlines():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(have + ("" if not have or have.endswith("\n") else "\n") + ".daex/\n", encoding="utf-8")


def confine(path: Path) -> None:
    """The agent of this copy works in a sandbox (sandbox.py): git must not run for it, outside, what
    it wrote. A hook can be a file of the project."""
    _mark(path).touch()


def _mark(path: Path) -> Path:
    return path.parent / f"{path.name}.sandboxed"


def _careful(path: Path) -> tuple[str, ...]:
    return ("-c", f"core.hooksPath={os.devnull}", "-c", "diff.ignoreSubmodules=dirty") if _mark(path).exists() else ()


def _but_repositories(path: Path) -> list[str]:
    """What git is to look at in a confined copy: not a repository made inside it, whose own settings
    can name programs that git then runs."""
    if not _mark(path).exists():
        return []
    inside = [Path(folder).relative_to(path) for folder, dirs, files in os.walk(path)
              if ".git" in (*dirs, *files) and Path(folder) != path]
    return ["--", ".", *(f":(exclude,literal){p.as_posix()}" for p in inside)]


def commit(path: Path, message: str, agent: str) -> None:
    """Commit whatever is not yet, if anything. The repository's hooks run as for any commit,
    unless the copy is confined."""
    careful = _careful(path)
    _git(path, *careful, "add", "-A", *_but_repositories(path))
    if not _git(path, *careful, "diff", "--cached", "--quiet")[0]:
        return
    subject = " ".join(message.split())[:72] or "work"
    code, out = _git(path, *careful, *_as(agent), "commit", "-q", "-m", subject, "-m", f"Made by {agent} for DAEX.")
    if code:
        raise WorktreeError(f"the changes are in the agent's copy but could not be committed: {out[-300:]}")


def changes(project: Path, path: Path, branch: str) -> dict | None:
    """What the work at `path` has that the project has not: files and a short count."""
    if path.is_dir() and _is_copy(path):
        stat = _git(path, "diff", "--shortstat", BASE, "HEAD")[1]
        files = _git(path, "diff", "--name-only", BASE, "HEAD")[1]
        return {"branch": branch, "stat": stat, "files": files.splitlines()[:200]} if stat else None
    _, files = _git(project, "diff", "--name-only", f"HEAD...{branch}")
    code, stat = _git(project, "diff", "--shortstat", f"HEAD...{branch}")
    if code or not stat:
        return None
    return {"branch": branch, "stat": stat, "files": files.splitlines()[:200]}


def keep(project: Path, path: Path, branch: str, task: str, agent: str) -> tuple[dict | None, str]:
    """Commit what a turn changed to the agent's branch: the changes not landed yet, and a line to say so."""
    try:
        commit(path, task, agent)
        kept = changes(project, path, branch)
    except WorktreeError as exc:
        return None, f"({exc})"
    return kept, f"({kept['stat']}, in its own copy; /land brings it into your project)" if kept else ""


def diff(project: Path, path: Path, branch: str) -> str:
    """What landing would bring in, to approve from."""
    out = (_git(path, "diff", BASE, "HEAD") if _is_copy(path) else _git(project, "diff", f"HEAD...{branch}"))[1]
    loose = len(_git(path, *_careful(path), "status", "--porcelain", *_but_repositories(path))[1].splitlines())
    return out + (f"\n(and {loose} file(s) it changed after its last reply)" if loose else "")


def land(project: Path, path: Path, branch: str, agent: str) -> tuple[bool, str]:
    """Rebase the branch onto the one checked out in the project and fast-forward that to it.
    Uncommitted work in the project is never overwritten: git refuses, and it is said why."""
    commit(path, "unfinished work", agent)
    had = changes(project, path, branch)
    if not had:
        return False, "There is nothing to land: no changes that the project does not have."
    if _is_copy(path):
        why = _land_copy(project, path)
        return not why, why or f"Landed in {project.name}: {had['stat']}."
    code, target = _git(project, "symbolic-ref", "-q", "--short", "HEAD")
    if code:
        return False, f"Not landed: the project is not on a branch. The work is on {branch}."
    code, _ = _git(path, *_careful(path), *_as(agent), "rebase", "-q", target)
    if code:
        _git(path, *_careful(path), "rebase", "--abort")
        return False, f"Not landed: it conflicts with {target}. The work is still on {branch}."
    code, out = _git(project, "merge", "--ff-only", "-q", branch)
    if code:
        if "would be overwritten" in out:
            files = [line.strip() for line in out.splitlines() if line.startswith(("\t", "    "))]
            return False, (f"Not landed: you have uncommitted changes in {', '.join(files[:3]) or 'the same files'}. "
                           f"The work is still on {branch}.")
        return False, f"Not landed: {out[:200]}. The work is still on {branch}."
    return True, f"Landed on {target}: {had['stat']}."


def remove(project: Path, path: Path, branch: str, agent: str = "agent") -> str:
    """Take the copy away. Returns what stays, the branch or the plain copy, if it has work
    that has not landed."""
    if path.is_dir() and _is_copy(path):
        try:
            commit(path, "unfinished work", agent)
        except WorktreeError:
            return str(path)
        if changes(project, path, branch):
            return str(path)
        shutil.rmtree(path, ignore_errors=True)
        _mark(path).unlink(missing_ok=True)
        return ""
    if path.is_dir():
        try:
            commit(path, "unfinished work", agent)
        except WorktreeError:
            return branch  # it cannot be kept on the branch, so the copy itself stays
        _git(project, "worktree", "remove", "--force", str(path))
        _mark(path).unlink(missing_ok=True)
    _git(project, "worktree", "prune")
    if changes(project, path, branch):
        return branch
    _git(project, "branch", "-D", branch)
    return ""
