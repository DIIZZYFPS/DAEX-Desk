"""Run a command so that it can change only the agent's copy of the project.

gate.py reads a command's words, and cannot know what a script does once it runs. Here the system
itself holds it: everything is there to read, but only the copy (and a temporary folder of its own)
can be written, the places where keys are kept are hidden, and there is no network unless given.

    Linux     bubblewrap (bwrap), in namespaces of its own
    macOS     sandbox-exec, which Apple ships but no longer documents. Looser: see _seatbelt
    others    nothing yet: `find` returns None, and gate.py asks as it does without one

A box is only used after it was tried (`_holds`): one that cannot be made here, or does not hold, is
no box. It confines what goes ahead without asking; what the user approves runs as they saw it.

What it does not stop: reading the rest of the disk, using up the machine, and, with the network on,
speaking to programs that listen on this machine.
"""

import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

MODES = ("auto", "off", "require")  # workers.sandbox: where it can be had, never, or not without

# Under the home folder: where keys and sign-ins are kept. Hidden, whatever else is readable.
HIDDEN = [".ssh", ".gnupg", ".aws", ".azure", ".kube", ".password-store", ".mozilla", ".docker", ".claude", ".claude.json",
          ".codex", ".gemini", ".netrc", ".git-credentials", ".npmrc", ".pypirc", ".pgpass", ".cargo/credentials.toml",
          ".config/daex", ".config/gh", ".config/gcloud", ".config/git/credentials", ".config/google-chrome", ".config/chromium",
          ".config/BraveSoftware", ".config/opencode", ".local/share/opencode", ".local/share/keyrings", ".local/state/daex",
          ".cache/huggingface/token", "Library/Keychains", "Library/Application Support/Google/Chrome",
          "Library/Application Support/Firefox", "Library/Cookies"]
# Where build tools keep what they fetched or built. They fail if they cannot write there, so they
# may, to a layer that is thrown away after the command.
CACHES = [".cache", ".cargo", ".npm", ".bun", ".gradle", ".m2", ".nuget", ".pub-cache", ".rustup", "go", ".local/share/pnpm",
          ".local/share/uv", ".ccache", ".matplotlib", ".ipython", ".keras", ".nv"]
DEVICES = ["dri", "kfd", "nvidia*", "shm"]  # in /dev: a GPU, where there is one
# Variables that name a way out (a desktop, a key agent), or hold a key
_PRIVATE = re.compile(r"^(DBUS_SESSION_BUS_ADDRESS|SSH_AUTH_SOCK|SSH_AGENT_PID|GPG_AGENT_INFO|DISPLAY|WAYLAND_DISPLAY|XDG_RUNTIME_DIR|"
                      r"DOCKER_HOST|TMUX|DAEX_\w+)$|(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)$", re.I)
# What a command says when the box stopped it
_STOPPED = re.compile(r"read-only file system|network is unreachable|name or service not known|name resolution|could not resolve|"
                      r"ENETUNREACH|EAI_AGAIN|ENOTFOUND|EROFS|operation not permitted|no route to host|connection refused", re.I)


def private_places() -> list[Path]:
    """Where keys and sign-ins are kept on this machine, and DAEX's own folders, there or not."""
    config, state = os.environ.get("XDG_CONFIG_HOME"), os.environ.get("XDG_STATE_HOME")
    return list(dict.fromkeys([Path.home() / h for h in HIDDEN] + [Path(p) / "daex" for p in (config, state) if p]))


@dataclass
class Box:
    """One copy's sandbox. `writes` are folders it may change besides the copy, for an agent that
    keeps things of its own (agents.py)."""
    kind: str  # bwrap or seatbelt
    copy: Path  # the top of the copy: all of it can be changed but its .git
    project: Path  # the folder it is a copy of, readable
    git: Path | None = None  # the repository the copy belongs to, readable
    writes: list[Path] = field(default_factory=list)
    reads: list[Path] = field(default_factory=list)  # programs it needs, should they lie under what is covered
    overlays: bool = True
    tmp: Path | None = None

    def wrap(self, command: list[str], cwd: Path, network: bool) -> list[str]:
        if self.tmp is None:
            self.tmp = Path(tempfile.mkdtemp(prefix="daex-box-"))
        return (self._bwrap if self.kind == "bwrap" else self._seatbelt)(command, cwd, network)

    def close(self) -> None:
        if self.tmp:
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.tmp = None

    def environment(self, env: dict | None = None) -> dict:
        """For a command that nobody looked at: without keys, and without ways to the desktop."""
        out = {k: v for k, v in (os.environ if env is None else env).items() if not _PRIVATE.search(k)}
        return {**out, **({"TMPDIR": str(self.tmp)} if self.kind == "seatbelt" and self.tmp else {"TMPDIR": "/tmp"})}

    def note(self, output: str, network: bool) -> str:
        """For a command that failed: whether the box may be why, and what to do then."""
        if not _STOPPED.search(output):
            return ""
        return ("\n(This ran in a sandbox: it can write only in the project folder and /tmp, not to .git"
                + ("" if network else ", and has no internet or access to servers on this machine")
                + ". If the task needs more than that, run it again with outside=true: the user is asked.)")

    def _hidden(self) -> list[Path]:
        return [p for p in private_places() if p.exists() and not any(_within(w, p) or _within(p, w) for w in self.writes)]

    # ---- Linux ----
    def _bwrap(self, command: list[str], cwd: Path, network: bool) -> list[str]:
        out = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-cgroup-try", "--ro-bind", "/", "/", "--dev", "/dev"]
        for pattern in DEVICES:
            for device in sorted(Path("/dev").glob(pattern)):
                if device.name != "shm":  # that one is made new by --dev
                    out += ["--dev-bind", str(device), str(device)]
        # /run and /tmp hold the sockets of other programs: the desktop's, docker's, tmux's
        out += ["--proc", "/proc", "--tmpfs", "/run", "--tmpfs", "/var/tmp", "--bind", str(self.tmp), "/tmp"]
        for needed in ("/run/systemd/resolve", "/run/NetworkManager", "/run/resolvconf", "/run/current-system", "/run/opengl-driver"):
            out += ["--ro-bind-try", needed, needed]
        if not network:
            out += ["--unshare-net"]
        seen = [p for p in (*self.reads, self.git, self.project) if p]
        # one that holds such places, as a home folder that was opened does, goes under what covers them
        wide = [p for p in seen if any(_within(h.resolve(), p) and h.resolve() != p for h in self._hidden())]
        for place in wide:
            out += ["--ro-bind", str(place), str(place)]
        if self.overlays:
            for cache in (Path.home() / c for c in CACHES):
                if cache.is_dir() and not cache.is_symlink() and not any(_within(p, cache) for p in (self.copy, *self.writes)):
                    out += ["--overlay-src", str(cache), "--tmp-overlay", str(cache)]
        for hidden in self._hidden():
            real = hidden.resolve()  # nothing can be put over a link
            out += ["--tmpfs", str(real)] if real.is_dir() else ["--ro-bind", "/dev/null", str(real)]
        # again, as any of these may lie under what was covered above
        for place in seen:
            if place not in wide:
                out += ["--ro-bind", str(place), str(place)]
        for place in (self.copy, *self.writes):
            out += ["--bind", str(place), str(place)]
        # git runs what the files in there say, also when DAEX or the user next calls it
        if (self.copy / ".git").exists():
            out += ["--ro-bind", str(self.copy / ".git"), str(self.copy / ".git")]
        return [*out, "--chdir", str(cwd), "--", *command]

    # ---- macOS ----
    def _seatbelt(self, command: list[str], cwd: Path, network: bool) -> list[str]:
        """Everything is allowed but writing elsewhere, reading keys, and the network. Programs can still ask
        the system's services for things, so those that start others for them are refused by name."""
        def paths(kind: str, *which) -> str:
            return " ".join(f'({kind} "{_quoted(os.path.realpath(p))}")' for p in which)
        caches = [p for p in (Path.home() / "Library/Caches", Path.home() / ".cache", Path.home() / ".npm/_cacache",
                              Path.home() / ".cargo/registry", Path.home() / "go/pkg") if p.exists()]
        rules = ["(version 1)", "(allow default)", "(deny file-write*)",
                 f"(allow file-write* {paths('subpath', self.copy, self.tmp, '/tmp', *self.writes, *caches)})",
                 '(allow file-write* (literal "/dev/null") (literal "/dev/tty") (literal "/dev/stdout") (literal "/dev/stderr") (regex #"^/dev/fd/"))',
                 f"(deny file-write* {paths('subpath', self.copy / '.git')} {paths('literal', self.copy / '.git')})",
                 '(deny process-exec (literal "/bin/launchctl") (literal "/usr/bin/open") (literal "/usr/bin/osascript") (literal "/usr/bin/at") (literal "/usr/bin/crontab"))']
        if hidden := self._hidden():
            rules.append(f"(deny file-read* {paths('subpath', *hidden)})")
        if not network:
            rules.append("(deny network*)")
        return ["/usr/bin/sandbox-exec", "-p", "\n".join(rules), *command]


def _quoted(path: str) -> str:
    return path.replace("\\", "\\\\").replace('"', '\\"')


def _within(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _repository(copy: Path) -> Path | None:
    """The folder of the repository the copy is a worktree of."""
    try:
        done = subprocess.run(["git", "-C", str(copy), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    found = Path(done.stdout.strip()) if done.returncode == 0 and done.stdout.strip() else None
    return found if found and not _within(found, copy) else None


def _holds(kind: str, overlays: bool) -> bool:
    """Whether such a box works here: the copy can be written, and what is beside it and its .git cannot."""
    with tempfile.TemporaryDirectory(prefix="daex-try-") as folder:
        base = Path(folder).resolve()
        (base / "copy/.git").mkdir(parents=True)
        box = Box(kind, base / "copy", base, overlays=overlays)
        script = "echo x > in; (echo x > ../out) 2>/dev/null; (echo x > .git/out) 2>/dev/null; echo tried"
        try:
            done = subprocess.run(box.wrap(["/bin/sh", "-c", script], base / "copy", False), cwd=base / "copy", env=box.environment(),
                                  capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return False
        finally:
            box.close()
        return "tried" in done.stdout and (base / "copy/in").exists() and not (base / "out").exists() and not (base / "copy/.git/out").exists()


@functools.cache
def available() -> tuple[str, bool] | None:
    """What can be had on this machine: the kind, and whether caches can be written to a layer. It is tried once."""
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return next((("bwrap", overlays) for overlays in (True, False) if _holds("bwrap", overlays)), None)
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists() and _holds("seatbelt", False):
        return "seatbelt", False
    return None


def why_not() -> str:
    """Why there is none, and what would change that."""
    if sys.platform.startswith("linux"):
        return ("bubblewrap does not work here: the system may not allow user namespaces" if shutil.which("bwrap")
                else "bubblewrap is not installed (the package is usually called bubblewrap)")
    return "sandbox-exec does not hold here" if sys.platform == "darwin" else "DAEX has none for this system yet"


def find(mode: str, copy: Path, project: Path, writes: list[str] | None = None) -> Box | None:
    """The box for an agent's copy, or None: not wanted, or not to be had (an error if `mode` requires it)."""
    if mode == "off":
        return None
    had = available()
    if had is None:
        if mode == "require":
            raise RuntimeError(f"workers.sandbox is \"require\", and there is none: {why_not()}")
        return None
    top, copy = copy, copy.resolve()
    while not (top / ".git").exists() and top != top.parent:  # the project may be a part of a repository
        top = top.parent
    copy = top.resolve() if (top / ".git").exists() else copy
    places = [p for w in writes or [] if (p := Path(w).expanduser().resolve()).exists()]
    return Box(had[0], copy, project.resolve(), _repository(copy), places, overlays=had[1])
