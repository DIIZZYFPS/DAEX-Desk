"""The coding agents Icarus can hand work to: DAEX's own, and programs that speak the Agent
Client Protocol.

`daex` is this harness itself (agent_stdio.py) on the config's models.worker, or the main model:
a local one, a hosted one, whatever is set up. It has the hands given in setup, and every change
and command it makes goes through gate.py. The others are separate programs.

DAEX runs each one as it is published and as its user set it up: its sign-in, models and
plan are its own, and DAEX never reads its credentials. Any ACP agent works. The ones below
need no configuration once installed; config.json's `agents` changes them or adds others:

    "agents": {
      "antigravity": {"model": "gemini-4-neon"},
      "opencode":    {"env": {"MY_KEY": "secret:my-key"}},
      "mine":        {"title": "Mine", "command": ["my-agent", "--acp"], "modes": {"read": "plan"}},
      "gemini":      {"enabled": false}
    }

`writes` names the folders an agent keeps things of its own in (sign-in, history), such as
["~/.mine"]: it then runs in a sandbox (sandbox.py) where it can change only those and its copy.
None of the ones below has it set: a folder left out could cost you its sign-in.

`modes` names the agent's own mode for each of DAEX's (gate.MODES), where it has one that
fits; the others run in the mode it starts in, and what it asks goes through gate.py. Claude Code
and Codex start in modes that judge for themselves, so here they are told to ask.

Some need an adapter from npm. `daex agent add NAME` puts it in a folder of DAEX's own (home()), at
the version DAEX was tried with: nothing global, no root, and nothing to add to the PATH.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import daexconfig

KNOWN: dict[str, dict] = {
    "daex": {"title": "DAEX", "builtin": True, "aliases": ["local"]},
    "antigravity": {"title": "Antigravity", "command": ["agy", "acp"], "aliases": ["agy"],
                    "modes": {"read": "plan"}, "install": "https://antigravity.google (1.5 or newer)", "signin": ["agy"]},
    "claude": {"title": "Claude Code", "command": ["claude-agent-acp"],
               "modes": {"read": "plan", "ask": "default", "auto": "default"},
               # the Claude Code already here, if the adapter can drive it; else the one it comes with
               "uses": {"CLAUDE_CODE_EXECUTABLE": ["claude", "2.1.327"]},
               "package": "@agentclientprotocol/claude-agent-acp@0.118.1", "size": "380 MB",
               "keeps": "~/.claude/plans",
               "signin": ["claude", "auth", "login"], "site": "https://claude.com/claude-code"},
    "codex": {"title": "Codex", "command": ["codex-acp"],
              # read-only asks before each change; workspace-write changes its copy, and asks beyond it
              "modes": {"read": "read-only", "ask": "read-only", "auto": "workspace-write"},
              "package": "@agentclientprotocol/codex-acp@2.16.1", "size": "430 MB",
              "signin": ["codex", "login"]},
    "gemini": {"title": "Gemini CLI", "command": ["gemini", "--acp"], "modes": {"read": "plan"},
               "install": "npm install -g @google/gemini-cli", "signin": ["gemini"]},
    "opencode": {"title": "OpenCode", "command": ["opencode", "acp"], "modes": {"read": "plan"},
                 "install": "https://opencode.ai", "signin": ["opencode", "auth", "login"]},
}
NODE = 22  # the oldest Node.js the adapters run on


def home() -> Path:
    """Where `daex agent add` puts adapters, a folder for each."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "daex/agents"


class InstallError(RuntimeError):
    pass


@dataclass
class AgentSpec:
    name: str
    title: str
    command: list[str]
    env: dict[str, str] = field(default_factory=dict)  # as configured: keys stay references
    modes: dict[str, str] = field(default_factory=dict)
    model: str = ""  # "": the agent's own choice
    aliases: list[str] = field(default_factory=list)
    install: str = ""
    uses: dict[str, list[str]] = field(default_factory=dict)  # variables naming a program already installed: [it, oldest that will do]
    package: str = ""  # its adapter on npm, at the version DAEX was tried with
    size: str = ""  # what that takes on disk
    signin: list[str] = field(default_factory=list)  # what signs in to it
    keeps: str = ""  # a folder for notes of its own, outside the project: writing there is no change to it
    site: str = ""  # where the program it signs in with comes from
    writes: list[str] | None = None  # the folders it keeps things in: named in the config, it runs in a sandbox with those
    builtin: bool = False  # this harness (agent_stdio.py), not a program of its own
    problem: str = ""  # why the built-in one cannot work

    @property
    def missing(self) -> str:
        """Why it cannot be started, to follow its name; "" when it can."""
        if self.builtin:
            return self.problem
        if self.command and self.which(self.command[0]):
            return ""
        how = f"daex agent add {self.name}" if self.package else self.install
        return f"is not installed here ({self.command[0] if self.command else 'no command'})." + (f" {how}" if how else "")

    @property
    def installed(self) -> bool:
        return not self.missing

    def notes(self, call: dict) -> bool:
        """Whether a step only wrote notes the agent keeps for itself."""
        paths = [Path(str(p["path"])) for p in call.get("locations") or [] if isinstance(p, dict) and p.get("path")]
        return bool(self.keeps and paths) and all(p.resolve().is_relative_to(Path(self.keeps).expanduser().resolve()) for p in paths)

    @property
    def folder(self) -> Path:
        return home() / self.name

    def path(self) -> str:
        """The PATH it is looked for and run with: this one's first, then what DAEX installed, and
        the Node.js that installed it (a service's PATH often lacks nvm's and the like)."""
        out = [os.environ.get("PATH") or os.defpath]
        if self.package and (bin_ := self.folder / "node_modules/.bin").is_dir():
            out.append(str(bin_))
            try:
                out.append(str(json.loads((self.folder / "daex.json").read_text())["node"]))
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return os.pathsep.join(out)

    def which(self, program: str) -> str | None:
        return shutil.which(program, path=self.path())

    def version(self) -> str:
        """The adapter's version, if DAEX installed it."""
        name = self.package.rpartition("@")[0]
        try:
            return str(json.loads((self.folder / "node_modules" / name / "package.json").read_text())["version"]) if name else ""
        except (OSError, ValueError, KeyError, TypeError):
            return ""

    @property
    def outdated(self) -> bool:
        have = self.version()
        return bool(have) and have != self.package.rpartition("@")[2]

    def how_to_sign_in(self) -> str:
        """The command to type, as it can be typed here."""
        if not self.signin:
            return f"run {self.command[0]} once by itself" if self.command else ""
        program, *rest = self.signin
        if shutil.which(program) is None:
            found = self.which(program)
            if found is None and self.site:
                return f"install {self.title} ({self.site}), then: {' '.join(self.signin)}"
            program = found or program
        return " ".join([f'"{program}"' if " " in program else program, *rest])

    def environment(self) -> dict[str, str]:
        """What its process gets: this one's, the programs it can reuse, and the config's."""
        out = {**os.environ, "PATH": self.path()}
        for variable, (program, oldest) in self.uses.items():
            if variable not in out and (found := shutil.which(program)) and _version(found) >= _numbers(oldest):
                out[variable] = found
        for k, v in self.env.items():
            if (value := daexconfig.resolve(str(v))) is not None:
                out[k] = value
        return out


def load(cfg: dict | None = None) -> list[AgentSpec]:
    cfg = daexconfig.load() if cfg is None else cfg
    mine = cfg.get("agents") if isinstance(cfg.get("agents"), dict) else {}
    out = []
    for name in [*KNOWN, *(n for n in mine if n not in KNOWN)]:
        own = mine.get(name) if isinstance(mine.get(name), dict) else {}
        spec = {**KNOWN.get(name, {}), **own}
        builtin = bool(KNOWN.get(name, {}).get("builtin")) and not own.get("command")
        if own.get("enabled") is False or not (spec.get("command") or builtin):
            continue
        out.append(AgentSpec(name=name, title=str(spec.get("title") or name), builtin=builtin,
                             problem=_unready(cfg) if builtin else "",
                             command=[str(c) for c in spec.get("command") or []], env=dict(spec.get("env") or {}),
                             modes=dict(spec.get("modes") or {}), model=str(spec.get("model") or ""),
                             aliases=list(spec.get("aliases") or []), writes=[str(w) for w in spec["writes"]] if isinstance(spec.get("writes"), list) else None, install=str(spec.get("install") or ""),
                             **({} if own.get("command") else {k: KNOWN.get(name, {})[k] for k in ("uses", "package", "size", "signin", "site", "keeps")
                                                              if k in KNOWN.get(name, {})})))
    return out


def _numbers(text: str) -> tuple[int, ...]:
    found = re.search(r"\d+(?:\.\d+)+|\d+", text)
    return tuple(int(n) for n in found[0].split(".")) if found else ()


def _version(program: str) -> tuple[int, ...]:
    no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        return _numbers(subprocess.run([program, "--version"], capture_output=True, text=True, timeout=10,
                                       stdin=subprocess.DEVNULL, **no_window).stdout)
    except (OSError, subprocess.SubprocessError):
        return ()


def add(spec: AgentSpec) -> str:
    """Install its adapter, or bring it to the version DAEX was tried with; what was done.
    It is made beside the one in use and takes its place only once whole."""
    if not spec.package:
        raise InstallError(f"{spec.title} is not DAEX's to install" + (f": {spec.install}" if spec.install else ""))
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        raise InstallError(f"it needs Node.js {NODE} or newer, with npm: https://nodejs.org")
    if (have := _version(node)) < (NODE,):
        raise InstallError(f"it needs Node.js {NODE} or newer, and this is {'.'.join(map(str, have)) or 'unknown'}: https://nodejs.org")
    fresh, old = home() / f".{spec.name}.new", home() / f".{spec.name}.old"
    for left in (fresh, old):
        shutil.rmtree(left, ignore_errors=True)
    fresh.mkdir(parents=True)
    try:
        (fresh / "package.json").write_text('{"private": true}')
        no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        done = subprocess.run([npm, "install", "--prefix", str(fresh), "--save-exact", "--no-audit", "--no-fund", "--loglevel=error", spec.package],
                              cwd=fresh, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=1800, **no_window)
        if done.returncode:
            raise InstallError("npm could not install it: " + " ".join((done.stderr or done.stdout).split())[-400:])
        (fresh / "daex.json").write_text(json.dumps({"node": str(Path(node).parent)}))
        if spec.folder.exists():
            spec.folder.rename(old)
        fresh.rename(spec.folder)
    except (OSError, subprocess.SubprocessError) as exc:
        if old.exists() and not spec.folder.exists():
            old.rename(spec.folder)
        raise InstallError(f"it was not installed: {exc}") from exc
    finally:
        for left in (fresh, old):
            shutil.rmtree(left, ignore_errors=True)
    return f"{spec.title}'s adapter {spec.version()} is in {spec.folder}"


def remove(spec: AgentSpec) -> bool:
    """Take away what add() installed. The agent itself, and its sign-in, are not DAEX's."""
    if not spec.package or not spec.folder.is_dir():
        return False
    shutil.rmtree(spec.folder)
    return True


def _unready(cfg: dict) -> str:
    if daexconfig.model_for(cfg, "worker") is None:
        return "has no model to work with: daex config shows what is set up."
    if not {"write", "run"} & set((cfg.get("agent") or {}).get("hands") or []):
        return "was only given reading: /settings gives it changing files and running commands."
    return ""


def preferred(specs: list[AgentSpec], cfg: dict | None = None) -> AgentSpec | None:
    """Who gets work nobody was named for: workers.prefer, else the first that can be started."""
    cfg = daexconfig.load() if cfg is None else cfg
    ready = [s for s in specs if s.installed]
    wanted = find(str((cfg.get("workers") or {}).get("prefer") or ""), ready)
    return wanted or (ready[0] if ready else None)


def find(name: str, specs: list[AgentSpec] | None = None) -> AgentSpec | None:
    wanted = str(name or "").strip().lower()
    specs = load() if specs is None else specs
    return next((s for s in specs if s.name.lower() == wanted), None) or next(
        (s for s in specs if wanted in (a.lower() for a in s.aliases)), None)


def limit(cfg: dict | None = None) -> int:
    """How many may work at once; 0: as many as are asked for. The default, 3, is ADR-0002's
    cautious start, not a measure of any machine: raise it to what your plan or server takes."""
    cfg = daexconfig.load() if cfg is None else cfg
    return int((cfg.get("workers") or {}).get("max") or 0)
