"""Where the Portal keeps things, its settings, the local token and the device records."""

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent  # agent_stdio.py and the agent's modules
DEFAULT_PORT = 8795


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "daex"


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "daex"


@dataclass
class Settings:
    """How a new session's agent is run. Read from the TUI's setup (config.json)."""

    root: str = str(Path.home())
    endpoint: str = "http://127.0.0.1:8080/v1"
    budget: int = 0  # 0: sized from the model (harness.size_budget)
    max_turns: int = 15
    embedder: str = "http://127.0.0.1:8090/v1"  # for the conversation store's search
    hands: tuple[str, ...] = ("read",)  # what the agent may do; write and run are gated

    @classmethod
    def load(cls) -> "Settings":
        try:
            saved = json.loads((config_dir() / "config.json").read_text())
        except (OSError, ValueError):
            return cls()
        return cls(
            root=str(saved.get("root") or cls.root),
            endpoint=str(saved.get("endpoint") or cls.endpoint),
            budget=int(saved.get("budget") or 0),
            max_turns=int(saved.get("maxTurns") or cls.max_turns),
            embedder=str(saved.get("embedder") or cls.embedder),
            hands=tuple(h for h in saved.get("hands") or ["read"] if h in ("read", "write", "run")),
        )


def _private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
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
        token = path.read_text().strip()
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
        saved = json.loads(devices_file().read_text())
        return [Device(**d) for d in saved.get("devices", [])]
    except (OSError, ValueError, TypeError):
        return []


def save_devices(devices: list[Device]) -> None:
    _private(devices_file(), json.dumps({"devices": [d.__dict__ for d in devices]}, indent=2) + "\n")
