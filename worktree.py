"""A worker's own copy of a project: a git worktree on a branch of its own (ADR-0002).

It lives in the project's .daex/worktrees/, which .git/info/exclude hides from git. Each turn
that changed something is committed to the worker's branch; `land` brings the branch into the
one the project has checked out, and only when asked. Nothing is ever pushed.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path


class WorktreeError(RuntimeError):
    pass


@dataclass
class Worktree:
    path: Path  # the top of the copy
    cwd: Path  # the project's folder in it: below `path` when the project is a part of a repository
    branch: str
    uncommitted: int = 0  # changes in the project when it was made, which the copy does not have


def _git(cwd: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          errors="replace", stdin=subprocess.DEVNULL)
    # warnings are only of interest when it failed: they would be taken for the answer
    return done.returncode, (done.stdout + (done.stderr if done.returncode else "")).strip()


def _as(name: str) -> tuple[str, ...]:
    """Commits carry the agent's name, so they are not taken for the user's, and are not signed."""
    return ("-c", f"user.name={name} (DAEX)", "-c", "user.email=daex@localhost", "-c", "commit.gpgsign=false")


def create(project: Path, name: str) -> Worktree:
    code, top = _git(project, "rev-parse", "--show-toplevel")
    if code:
        raise WorktreeError(f"{project.name} is not a git repository, so an agent cannot have its own "
                            "copy to work in. `git init` and a first commit make it one")
    if _git(project, "rev-parse", "--verify", "-q", "HEAD")[0]:
        raise WorktreeError(f"{project.name} has no commit yet: make a first one, for the agent to start from")
    prefix = _git(project, "rev-parse", "--show-prefix")[1]
    _, exclude = _git(project, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
    _exclude(Path(exclude))
    path, branch = project / ".daex/worktrees" / name, f"daex/{name}"
    path.parent.mkdir(parents=True, exist_ok=True)
    code, out = _git(project, "worktree", "add", "-q", "-b", branch, str(path), "HEAD")
    if code:
        raise WorktreeError(f"git could not make the agent's copy: {out[:300]}")
    made = Worktree(path, path / prefix, branch)
    if not made.cwd.is_dir():
        remove(project, path, branch)
        raise WorktreeError(f"{prefix.rstrip('/')} is not in the repository's last commit: commit it first")
    made.uncommitted = len(_git(project, "status", "--porcelain")[1].splitlines())
    return made


def _exclude(file: Path) -> None:
    have = file.read_text() if file.exists() else ""
    if ".daex/" not in have.splitlines():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(have + ("" if not have or have.endswith("\n") else "\n") + ".daex/\n")


def commit(path: Path, message: str, agent: str) -> None:
    """Commit whatever is not yet, if anything. The repository's hooks run as for any commit."""
    _git(path, "add", "-A")
    if not _git(path, "diff", "--cached", "--quiet")[0]:
        return
    subject = " ".join(message.split())[:72] or "work"
    code, out = _git(path, *_as(agent), "commit", "-q", "-m", subject, "-m", f"Made by {agent} for DAEX.")
    if code:
        raise WorktreeError(f"the changes are in the agent's copy but could not be committed: {out[-300:]}")


def changes(project: Path, branch: str) -> dict | None:
    """What the branch has that the project's checked-out commit has not: files and a short count."""
    _, files = _git(project, "diff", "--name-only", f"HEAD...{branch}")
    code, stat = _git(project, "diff", "--shortstat", f"HEAD...{branch}")
    if code or not stat:
        return None
    return {"branch": branch, "stat": stat, "files": files.splitlines()[:200]}


def land(project: Path, path: Path, branch: str, agent: str) -> tuple[bool, str]:
    """Rebase the branch onto the one checked out in the project and fast-forward that to it.
    Uncommitted work in the project is never overwritten: git refuses, and it is said why."""
    commit(path, "unfinished work", agent)
    had = changes(project, branch)
    if not had:
        return False, "There is nothing to land: no changes that your branch does not have."
    code, target = _git(project, "symbolic-ref", "-q", "--short", "HEAD")
    if code:
        return False, f"Not landed: the project is not on a branch. The work is on {branch}."
    code, _ = _git(path, *_as(agent), "rebase", "-q", target)
    if code:
        _git(path, "rebase", "--abort")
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
    """Take the copy away. Returns the branch if it stays, because it has work that has not landed."""
    if path.is_dir():
        try:
            commit(path, "unfinished work", agent)
        except WorktreeError:
            return branch  # it cannot be kept on the branch, so the copy itself stays
        _git(project, "worktree", "remove", "--force", str(path))
    _git(project, "worktree", "prune")
    if changes(project, branch):
        return branch
    _git(project, "branch", "-D", branch)
    return ""
