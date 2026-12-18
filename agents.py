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

`modes` names the agent's own mode for each of DAEX's (gate.MODES), where it has one that
fits; the others run in the mode it starts in, and what it asks goes through gate.py.
"""

import os
import shutil
from dataclasses import dataclass, field

import daexconfig

KNOWN: dict[str, dict] = {
    "daex": {"title": "DAEX", "builtin": True, "aliases": ["local"]},
    "antigravity": {"title": "Antigravity", "command": ["agy", "acp"], "aliases": ["agy"],
                    "modes": {"read": "plan"}, "install": "https://antigravity.google (1.5 or newer)"},
    "claude": {"title": "Claude Code", "command": ["claude-agent-acp"], "modes": {"read": "plan"},
               "uses": {"CLAUDE_CODE_EXECUTABLE": "claude"},
               "install": "npm install -g @agentclientprotocol/claude-agent-acp"},
    "codex": {"title": "Codex", "command": ["codex-acp"], "modes": {"read": "read-only"},
              "install": "npm install -g @agentclientprotocol/codex-acp"},
    "gemini": {"title": "Gemini CLI", "command": ["gemini", "--acp"], "modes": {"read": "plan"},
               "install": "npm install -g @google/gemini-cli"},
    "opencode": {"title": "OpenCode", "command": ["opencode", "acp"], "modes": {"read": "plan"},
                 "install": "https://opencode.ai"},
}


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
    uses: dict[str, str] = field(default_factory=dict)  # variables naming a program already installed
    builtin: bool = False  # this harness (agent_stdio.py), not a program of its own
    problem: str = ""  # why the built-in one cannot work

    @property
    def missing(self) -> str:
        """Why it cannot be started, to follow its name; "" when it can."""
        if self.builtin:
            return self.problem
        if self.command and shutil.which(self.command[0]):
            return ""
        return f"is not installed here ({self.command[0] if self.command else 'no command'})." + (f" {self.install}" if self.install else "")

    @property
    def installed(self) -> bool:
        return not self.missing

    def environment(self) -> dict[str, str]:
        """What its process gets: this one's, the programs it can reuse, and the config's."""
        out = dict(os.environ)
        for variable, program in self.uses.items():
            if variable not in out and (found := shutil.which(program)):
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
                             aliases=list(spec.get("aliases") or []), install=str(spec.get("install") or ""),
                             uses=dict(spec.get("uses") or {})))
    return out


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
