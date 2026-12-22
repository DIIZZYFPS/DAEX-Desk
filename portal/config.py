"""Where the Portal keeps things, its settings, the local token and the device records."""

import json
import os
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path

import daexconfig

REPO = Path(__file__).resolve().parent.parent  # agent_stdio.py and the agent's modules
DEFAULT_PORT = 8795


def config_dir() -> Path:
    return daexconfig.config_dir()


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "daex"


@dataclass
class Settings:
    """How a new session's agent is run, from the config (daexconfig.py). The agent reads its
    models and keys from the config itself; these are what the Portal needs to know."""

    root: str = str(Path.home())
    endpoint: str = ""  # the main model's server, when it is OpenAI-compatible (lent to devices)
    budget: int = 0  # 0: sized from the model (harness.size_budget)
    max_turns: int = 15
    worker_budget: int = 0  # the same for DAEX's own worker (agents.py)
    worker_turns: int = 50
    lead_budget: int = 0  # and for leads
    hands: tuple[str, ...] = ("read",)  # what the agent may do; write and run are gated
    lend: str = "local"  # lend the main model to devices: local, any or off
    lent_key: str | None = None  # the key the lent model needs upstream, if any
    lent_model: str = ""  # the model it is asked for by name (a hosted server serves many)
    signature: str = ""  # changes when what an agent was started with changes

    @classmethod
    def load(cls) -> "Settings":
        cfg = daexconfig.load()
        main = daexconfig.model_for(cfg, "main") or {}
        agent = cfg["agent"]
        budget, own = int(agent.get("budget") or 0), (cfg.get("models") or {}).get("worker")
        return cls(
            root=str(cfg.get("root") or cls.root),
            endpoint=str(main.get("url") or "") if main.get("kind") == "openai" else "",
            budget=budget,
            worker_budget=0 if own else budget,  # a set budget was chosen for the main model
            lead_budget=0 if (cfg.get("models") or {}).get("lead") else budget,
            worker_turns=int((cfg.get("workers") or {}).get("maxTurns") or 0) or sys.maxsize,
            max_turns=int(agent.get("maxTurns") or cls.max_turns),
            hands=tuple(h for h in agent.get("hands") or ["read"] if h in ("read", "write", "run")),
            lend=str(cfg["portal"].get("lendModel") or "local"),
            lent_key=main.get("key") if main.get("kind") == "openai" else None,
            lent_model=str(main.get("model") or ""),
            signature=daexconfig.signature(cfg),
        )

    def lent_upstream(self) -> str | None:
        """The model server devices may use through the Portal, or None if it is not lent."""
        if not self.endpoint or self.lend == "off":
            return None
        if self.lend == "local" and not daexconfig.is_local(self.endpoint):
            return None
        return self.endpoint


def _private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def approvals_file() -> Path:
    """The approvals policy the agents follow (gate.py): readable, and editable by hand."""
    return config_dir() / "approvals.json"


def token_file() -> Path:
    return config_dir() / "portal-token"


def local_token() -> str:
    """The token local clients present. Made on first use, readable only by this user."""
    path = token_file()
    try:
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    _private(path, token + "\n")
    return token


@dataclass
class Device:
    """A Tailscale device that may connect. `node` is its machine name in the tailnet."""

    name: str
    node: str
    login: str | None = None  # if set, the device must also belong to this Tailscale user
    may: list[str] = field(default_factory=lambda: ["chat", "read"])


def devices_file() -> Path:
    return config_dir() / "devices.json"


def load_devices() -> list[Device]:
    try:
        saved = json.loads(devices_file().read_text(encoding="utf-8"))
        return [Device(**d) for d in saved.get("devices", [])]
    except (OSError, ValueError, TypeError):
        return []


def save_devices(devices: list[Device]) -> None:
    _private(devices_file(), json.dumps({"devices": [d.__dict__ for d in devices]}, indent=2) + "\n")
