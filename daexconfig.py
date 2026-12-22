"""DAEX's one config: ~/.config/daex/config.json, and the keys it names in secrets.json.

Everything reads its settings here: the Portal and the agents it runs, the `daex` command, and
(through the same file and schema/v1/config.json) the TUI. Version 2 looks like this:

    {
      "version": 2,
      "you": "diizzy",
      "root": "/home/me/Projects/DAEX-Desk",          the setup's folder, always a project
      "providers": {
        "local":     {"kind": "openai", "url": "http://127.0.0.1:8080/v1"},
        "anthropic": {"kind": "anthropic", "key": "secret:anthropic"}
      },
      "models": {
        "main":   {"provider": "local", "model": "Qwen4-35B", "context": 0},
        "memory": null,                              summaries; null: the main model
        "worker": null,                              DAEX's own worker (agents.py); null: the main model
        "lead":   null,                              leads, who split up a feature (docs/agents.md); null: main
        "embed":  {"provider": "embed"}              recall's vectors; null: keywords only
      },
      "agent":  {"budget": 0, "maxTurns": 15, "temperature": 0.7, "hands": ["read"],
                 "compaction": "extractive"},
      "agents":  {"antigravity": {"model": "gemini-4-neon"}},   coding agents to hand work to (agents.py)
      "workers": {"max": 3},                       how many work at once; 0: no limit
      "web":    {"search": "tavily", "key": "secret:tavily"},   looking things up (web.py)
      "portal": {"port": 8795, "lendModel": "local", "localOnly": false},
      "discord": {"token": "secret:discord", "owner": "…", "dm": "full", "servers": {...}},   docs/discord.md
      "tui":    {"look": {...}}
    }

A provider is `openai` (any OpenAI-compatible server: llama.cpp, Ollama, vLLM, LM Studio,
OpenAI, OpenRouter, Groq...) or `anthropic` (the Messages API). Its `key` is a reference, never
the key: "secret:NAME" reads secrets.json (0600, next to this file), "env:VAR" an environment
variable. A key written straight into config.json still works; `daex doctor` says to move it.

The version 1 file the TUI wrote (flat: endpoint, model, root, budget, maxTurns, hands, look,
embedder) is read as version 2; `migrate` says whether anything changed, and `save` writes v2.
Keys this module does not know are kept, so an older or newer program does not lose them.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import budget

VERSION = 2
KINDS = ("openai", "anthropic", "chatgpt")  # chatgpt: a ChatGPT plan, signed in (chatgpt_auth.py)
ROLES = ("main", "worker", "lead", "memory", "embed")
HANDS = ("read", "write", "run")
WEB = ("tavily", "searxng", "off")
LEND = ("local", "any", "off")
COMPACTION = ("extractive", "summary")
SANDBOX = ("auto", "off", "require")  # sandbox.py
ACCESS = ("off", "read", "full")  # what a place on a chat platform gets (portal/places.py)
ANTHROPIC_URL = "https://api.anthropic.com"
CHATGPT_URL = "https://api.openai.com/v1"

DEFAULTS: dict = {
    "version": VERSION,
    "you": "",
    "root": "",
    "providers": {},
    "models": {"main": None, "worker": None, "lead": None, "memory": None, "embed": None},
    "agent": {"budget": 0, "maxTurns": 15, "temperature": 0.7, "hands": ["read"],
              "compaction": "extractive", "orchestrate": True},
    "agents": {},
    "workers": {"max": 3, "prefer": "daex", "maxTurns": 50, "chain": 6, "copyMB": 1000,
                "talk": True, "messages": 20, "wait": 50, "sandbox": "auto", "budget": "", "leads": True},
    "web": {"search": "tavily", "key": "secret:tavily", "url": ""},
    "portal": {"port": 8795, "lendModel": "local", "localOnly": False},
    "discord": {"token": "", "owner": "", "dm": "off", "servers": {}},
    "tui": {"look": {}},
}


# ---- where ----
def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "daex"


def config_file() -> Path:
    return config_dir() / "config.json"


def secrets_file() -> Path:
    return config_dir() / "secrets.json"


# ---- reading ----
def read(path: Path | None = None) -> tuple[dict, list[str]]:
    """The config as version 2, with defaults filled in, and what was wrong reading it.
    A missing file is the defaults; a broken one is the defaults and a problem."""
    path = path or config_file()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return complete({}), []
    except (OSError, ValueError) as exc:
        return complete({}), [f"{path} cannot be read: {exc}"]
    if not isinstance(raw, dict):
        return complete({}), [f"{path} is not a JSON object"]
    cfg, _ = migrate(raw)
    return cfg, validate(cfg)


def load(path: Path | None = None) -> dict:
    return read(path)[0]


def exists(path: Path | None = None) -> bool:
    return (path or config_file()).exists()


def complete(cfg: dict) -> dict:
    """`cfg` with every default it leaves out, nested; unknown keys are kept."""
    out = copy.deepcopy(DEFAULTS)
    _merge(out, copy.deepcopy(cfg))
    return out


def _merge(base: dict, extra: dict) -> None:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict) and k != "providers":
            _merge(base[k], v)
        else:
            base[k] = v


def migrate(raw: dict) -> tuple[dict, bool]:
    """Version 2 from what is on disk. Returns it and whether it differs from `raw`."""
    if raw.get("version") == VERSION:
        cfg = complete(raw)
        return cfg, cfg != raw
    old = dict(raw)
    cfg: dict = {k: v for k, v in old.items()
                 if k not in ("endpoint", "model", "budget", "maxTurns", "hands", "look",
                              "embedder", "temperature", "version")}
    providers: dict = {}
    models: dict = {"main": None, "memory": None, "embed": None}
    if old.get("endpoint"):
        providers["local"] = {"kind": "openai", "url": str(old["endpoint"]).rstrip("/")}
        models["main"] = {"provider": "local", "model": str(old.get("model") or ""), "context": 0}
    # The Portal searched the conversation store with an embedder on :8090 unless told otherwise.
    embedder = old.get("embedder", "http://127.0.0.1:8090/v1" if old.get("endpoint") else None)
    if embedder:
        providers["embed"] = {"kind": "openai", "url": str(embedder).rstrip("/")}
        models["embed"] = {"provider": "embed"}
    cfg["version"] = VERSION
    cfg["providers"] = providers
    cfg["models"] = models
    agent = {}
    if "budget" in old:
        agent["budget"] = int(old.get("budget") or 0)
    if old.get("maxTurns"):
        agent["maxTurns"] = int(old["maxTurns"])
    if isinstance(old.get("hands"), list):
        agent["hands"] = [h for h in old["hands"] if h in HANDS]
    if "temperature" in old:
        agent["temperature"] = float(old["temperature"])
    cfg["agent"] = agent
    if isinstance(old.get("look"), dict):
        cfg["tui"] = {"look": old["look"]}
    return complete(cfg), True


def validate(cfg: dict) -> list[str]:
    """What is wrong with a version 2 config, in words a person can act on."""
    problems: list[str] = []
    providers = cfg.get("providers")
    if not isinstance(providers, dict):
        return ["providers must be an object of named providers"]
    for name, p in providers.items():
        if not isinstance(p, dict):
            problems.append(f"provider {name} must be an object")
            continue
        if p.get("kind") not in KINDS:
            problems.append(f"provider {name}: kind must be one of {', '.join(KINDS)}")
        if p.get("kind") == "openai" and not p.get("url"):
            problems.append(f"provider {name}: an openai provider needs a url")
        if "timeout" in p and (not isinstance(p["timeout"], (int, float)) or p["timeout"] <= 0):
            problems.append(f"provider {name}: timeout must be a number of seconds")
        if p.get("url") and urlsplit(str(p["url"])).scheme not in ("http", "https"):
            problems.append(f"provider {name}: url must start with http:// or https://")
        if p.get("kind") == "anthropic" and not p.get("key"):
            problems.append(f"provider {name}: an anthropic provider needs a key (secret:NAME)")
    models = cfg.get("models") or {}
    for role in ROLES:
        m = models.get(role)
        if m is None:
            continue
        if not isinstance(m, dict):
            problems.append(f"models.{role} must be an object or null")
            continue
        if m.get("provider") not in providers:
            problems.append(f"models.{role}: no provider called {m.get('provider')!r}")
        elif providers[m["provider"]].get("kind") == "anthropic" and role == "embed":
            problems.append("models.embed: Anthropic has no embeddings; use an openai provider")
        if role != "embed" and m.get("provider") in providers and not m.get("model") \
                and providers[m["provider"]].get("kind") == "anthropic":
            problems.append(f"models.{role}: name the model, such as claude-sonnet-5-5")
        if m.get("context") not in (None, 0) and not (isinstance(m.get("context"), int) and m["context"] > 0):
            problems.append(f"models.{role}.context must be a number of tokens, or 0 to ask the server")
    agent = cfg.get("agent") or {}
    if not isinstance(agent.get("budget"), int) or agent["budget"] < 0:
        problems.append("agent.budget must be 0 (sized from the model) or a number of tokens")
    if not isinstance(agent.get("maxTurns"), int) or agent["maxTurns"] < 1:
        problems.append("agent.maxTurns must be 1 or more")
    if not isinstance(agent.get("temperature"), (int, float)) or not 0 <= agent["temperature"] <= 2:
        problems.append("agent.temperature must be between 0 and 2")
    if not isinstance(agent.get("hands"), list) or any(h not in HANDS for h in agent["hands"]):
        problems.append(f"agent.hands may hold only {', '.join(HANDS)}")
    if agent.get("compaction") not in COMPACTION:
        problems.append(f"agent.compaction must be one of {', '.join(COMPACTION)}")
    if not isinstance(agent.get("orchestrate"), bool):
        problems.append("agent.orchestrate must be true or false")
    agents = cfg.get("agents")
    if not isinstance(agents, dict):
        problems.append("agents must be an object of named agents")
    for name, a in (agents if isinstance(agents, dict) else {}).items():
        if not isinstance(a, dict):
            problems.append(f"agent {name} must be an object")
        elif "writes" in a and (not isinstance(a["writes"], list) or not all(isinstance(w, str) for w in a["writes"])):
            problems.append(f'agent {name}: writes must be a list of folders, such as ["~/.my-agent"]')
        elif "command" in a and (not isinstance(a["command"], list) or not a["command"]):
            problems.append(f'agent {name}: command must be a list, such as ["agy", "acp"]')
    most = (cfg.get("workers") or {}).get("max")
    if not isinstance(most, int) or most < 0:
        problems.append("workers.max must be a number, or 0 for no limit")
    steps = (cfg.get("workers") or {}).get("maxTurns")
    if not isinstance(steps, int) or steps < 0:
        problems.append("workers.maxTurns must be a number of steps, or 0 for no limit")
    if not isinstance((cfg.get("workers") or {}).get("prefer"), str):
        problems.append("workers.prefer must be an agent's name")
    chain = (cfg.get("workers") or {}).get("chain")
    if not isinstance(chain, int) or chain < 0:
        problems.append("workers.chain must be a number of rounds, or 0 for no limit")
    size = (cfg.get("workers") or {}).get("copyMB")
    if not isinstance(size, int) or size < 0:
        problems.append("workers.copyMB must be a number of megabytes, or 0 for no limit")
    if not isinstance((cfg.get("workers") or {}).get("talk"), bool):
        problems.append("workers.talk must be true or false")
    messages = (cfg.get("workers") or {}).get("messages")
    if not isinstance(messages, int) or messages < 0:
        problems.append("workers.messages must be a number of messages, or 0 for no limit")
    wait = (cfg.get("workers") or {}).get("wait")
    if not isinstance(wait, int) or wait < 1:
        problems.append("workers.wait must be a number of seconds, 1 or more")
    if (cfg.get("workers") or {}).get("sandbox") not in SANDBOX:
        problems.append(f"workers.sandbox must be one of {', '.join(SANDBOX)}")
    if not isinstance((cfg.get("workers") or {}).get("leads"), bool):
        problems.append("workers.leads must be true or false")
    try:
        budget.parse(str((cfg.get("workers") or {}).get("budget") or ""))
    except ValueError as exc:
        problems.append(f"workers.budget: {exc}")
    web = cfg.get("web")
    if not isinstance(web, dict) or web.get("search") not in WEB:
        problems.append(f"web.search must be one of {', '.join(WEB)}")
    elif web.get("url") and urlsplit(str(web["url"])).scheme not in ("http", "https"):
        problems.append("web.url must start with http:// or https://")
    elif web["search"] == "searxng" and not web.get("url"):
        problems.append("web.url must name the SearXNG server")
    portal = cfg.get("portal") or {}
    if portal.get("lendModel") not in LEND:
        problems.append(f"portal.lendModel must be one of {', '.join(LEND)}")
    if not isinstance(portal.get("port"), int) or not 0 < portal["port"] < 65535:
        problems.append("portal.port must be a port number")
    return problems + _discord_problems(cfg.get("discord"))


def _discord_problems(discord) -> list[str]:
    """Ids are text: as numbers they are too large for some JSON readers, which would change them."""
    if not isinstance(discord, dict):
        return ["discord must be an object"]
    out = []

    def is_id(value) -> bool:
        return isinstance(value, str) and value.isascii() and value.isdigit()

    if not isinstance(discord.get("token"), str):
        out.append("discord.token must be secret:NAME or env:VAR")
    if discord.get("owner") != "" and not is_id(discord.get("owner")):
        out.append('discord.owner must be your user id, in quotes: "123456789012345678"')
    if discord.get("dm") not in ACCESS:
        out.append(f"discord.dm must be one of {', '.join(ACCESS)}")
    servers = discord.get("servers")
    if not isinstance(servers, dict):
        return [*out, "discord.servers must be an object of servers by id"]
    for sid, server in servers.items():
        if not is_id(sid) or not isinstance(server, dict) or not isinstance(server.get("channels", {}), dict):
            out.append(f"discord server {sid} must be an id, with an object that has channels")
            continue
        for cid, rules in [("", server), *server.get("channels", {}).items()]:
            where = f"discord server {sid}" + (f", channel {cid}" if cid else "")
            if not isinstance(rules, dict) or (cid and cid != "*" and not is_id(cid)):
                out.append(f"{where}: a channel is an id (or *), with an object of rules")
                continue
            for key, known in (("access", ACCESS), ("respond", ("mention", "all")), ("memory", ("server", "channel"))):
                if key in rules and rules[key] not in known:
                    out.append(f"{where}: {key} must be one of {', '.join(known)}")
            if "web" in rules and not isinstance(rules["web"], bool):
                out.append(f"{where}: web must be true or false")
            if "project" in rules and not isinstance(rules["project"], str):
                out.append(f"{where}: project must be a project's name")
            for key in ("users", "roles"):
                if key in rules and not (isinstance(rules[key], list) and all(map(is_id, rules[key]))):
                    out.append(f"{where}: {key} must be a list of ids, each in quotes")
    return out


# ---- writing ----
def save(cfg: dict, path: Path | None = None) -> None:
    """Write the config whole or not at all, readable only by you."""
    _private(path or config_file(), json.dumps(cfg, indent=1) + "\n")


def _private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


# ---- secrets ----
def secrets(path: Path | None = None) -> dict[str, str]:
    try:
        saved = json.loads((path or secrets_file()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    keys = saved.get("keys") if isinstance(saved, dict) else None
    return {str(k): str(v) for k, v in (keys or {}).items()}


def set_secret(name: str, value: str | None, path: Path | None = None) -> None:
    """Keep a key under `name` (None removes it). The file is only ever 0600."""
    path = path or secrets_file()
    keys = secrets(path)
    if value is None:
        keys.pop(name, None)
    else:
        keys[name] = value
    _private(path, json.dumps({"keys": keys}, indent=1) + "\n")


def resolve(ref: str | None, path: Path | None = None) -> str | None:
    """The key a reference names: secret:NAME, env:VAR, or the text itself."""
    if not ref:
        return None
    ref = str(ref)
    if ref.startswith("secret:"):
        return secrets(path).get(ref.removeprefix("secret:")) or None
    if ref.startswith("env:"):
        return os.environ.get(ref.removeprefix("env:")) or None
    return ref


def is_reference(ref: str | None) -> bool:
    return not ref or str(ref).startswith(("secret:", "env:"))


# ---- what a role runs on ----
def model_for(cfg: dict, role: str = "main") -> dict | None:
    """The provider and model a role uses, as one dict (kind, url, key, model, context...),
    the key resolved. The memory and worker roles fall back to main; None when the role has none."""
    m = (cfg.get("models") or {}).get(role)
    if m is None and role in ("memory", "worker", "lead"):
        m = (cfg.get("models") or {}).get("main")
    if not isinstance(m, dict):
        return None
    p = (cfg.get("providers") or {}).get(m.get("provider"))
    if not isinstance(p, dict):
        return None
    out = {**p, **{k: v for k, v in m.items() if k != "provider"}, "name": m.get("provider")}
    if out.get("kind") == "anthropic":
        out["url"] = str(out.get("url") or ANTHROPIC_URL).rstrip("/")
    if out.get("kind") == "chatgpt":
        out["url"] = str(out.get("url") or CHATGPT_URL).rstrip("/")
    out["key"] = resolve(p.get("key"))
    out["keyRef"] = p.get("key")
    return out


def is_local(url: str | None) -> bool:
    """A server on this machine (or a private address): nothing said to it leaves the house."""
    import ipaddress

    host = (urlsplit(url or "").hostname or "").lower()
    if host == "localhost" or host.endswith((".local", ".ts.net")):  # this machine, the LAN, the tailnet
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")


def signature(cfg: dict) -> str:
    """Changes when anything an agent was started with changes (a worker then restarts)."""
    agent_part = {k: cfg.get(k) for k in ("providers", "models", "agent", "agents", "workers")}
    keys = {name: resolve(p.get("key")) for name, p in (cfg.get("providers") or {}).items()
            if isinstance(p, dict)}
    blob = json.dumps([agent_part, keys], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


# ---- dotted paths, for `daex config get/set` ----
def get_path(cfg: dict, dotted: str):
    node = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(dotted)
        node = node[part]
    return node


def set_path(cfg: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    node = cfg
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    if value is _UNSET:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value


_UNSET = object()


def unset_path(cfg: dict, dotted: str) -> None:
    set_path(cfg, dotted, _UNSET)


def parse_value(text: str):
    """A value typed on the command line: JSON when it is JSON (3, true, null, [..]), else text."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def shown(cfg: dict) -> dict:
    """The config to print: keys written into it are hidden (references are not secret)."""
    out = copy.deepcopy(cfg)
    for p in [*(out.get("providers") or {}).values(), out.get("web")]:
        if isinstance(p, dict) and p.get("key") and not is_reference(p["key"]):
            p["key"] = "••••" + str(p["key"])[-4:]
    discord = out.get("discord")
    if isinstance(discord, dict) and not is_reference(discord.get("token")):
        discord["token"] = "••••" + str(discord["token"])[-4:]
    return out
