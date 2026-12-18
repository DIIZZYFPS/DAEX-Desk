"""The coding agents Icarus can hand work to: programs that speak the Agent Client Protocol.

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

    @property
    def installed(self) -> bool:
        return bool(self.command) and shutil.which(self.command[0]) is not None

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
        if own.get("enabled") is False or not spec.get("command"):
            continue
        out.append(AgentSpec(name=name, title=str(spec.get("title") or name),
                             command=[str(c) for c in spec["command"]], env=dict(spec.get("env") or {}),
                             modes=dict(spec.get("modes") or {}), model=str(spec.get("model") or ""),
                             aliases=list(spec.get("aliases") or []), install=str(spec.get("install") or ""),
                             uses=dict(spec.get("uses") or {})))
    return out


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
