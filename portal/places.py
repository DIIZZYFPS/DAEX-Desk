"""Places: where on a chat platform somebody speaks to the agent, and what it may do there.

A place is named by its platform and ids, and the config says what it gets:

    discord:dm:USER                  the owner's direct messages (the config's discord.dm)
    discord:server:SERVER:CHANNEL    a server's channel (discord.servers)
    discord:server:SERVER:CHANNEL:THREAD    a thread in it, with the channel's rules

    full   the user's own agent: their sessions, projects, memory and tools. Only the owner is answered.
    read   a gated session. It only looks things up, knows nothing of the user's, and what it learns is
           kept in a database of its own (`store`), which no other session reads.
    off    nobody is answered.

The Portal decides by these rules itself, whatever the program that speaks for the platform asks for
(server.py's choose and receive, sessions.py's _command). A gated session carries its place in
`SessionRow.place`; every other session has none, and can never be reached from a `read` place.
"""

import re
from dataclasses import dataclass, replace
from pathlib import Path

import daexconfig
import projects

from .config import state_dir

PLACE = re.compile(r"discord:(?:dm:(?P<user>\d+)|server:(?P<server>\d+):(?P<channel>\d+)(?::(?P<thread>\d+))?)")


@dataclass(frozen=True)
class Access:
    level: str = "off"
    respond: str = "mention"  # or all: every message in the channel is for him
    memory: str = "server"  # what is learned is shared by the server's channels, or kept to each channel
    project: str = ""  # the one project a gated session can read, by name; "": none
    web: bool = True  # it can search the web and read public pages
    users: tuple[str, ...] = ()  # who is answered: these, or whoever has one of the roles; none named: anyone there
    roles: tuple[str, ...] = ()

    @property
    def gated(self) -> bool:
        return self.level != "full"


def parse(place: str) -> dict[str, str | None] | None:
    """Its ids by name, or None if it is not a place."""
    found = PLACE.fullmatch(place or "")
    return found.groupdict() if found else None


def access(cfg: dict, place: str) -> Access:
    """What the config gives this place: off unless it says otherwise."""
    ids, discord = parse(place), cfg.get("discord") or {}
    if ids is None:
        return Access()
    if ids["user"]:  # nobody else's messages are answered in private
        level = discord.get("dm") if ids["user"] == str(discord.get("owner") or "") else "off"
        return Access(level if level in daexconfig.ACCESS else "off", respond="all", memory="channel")
    server = (discord.get("servers") or {}).get(ids["server"])
    channels = server.get("channels") if isinstance(server, dict) else None
    if not isinstance(channels, dict):
        return Access()
    rules = channels.get(ids["channel"], channels.get("*"))
    if not isinstance(rules, dict):
        return Access()
    rules = {**{k: v for k, v in server.items() if k not in ("name", "channels")}, **rules}
    level = rules.get("access", "read")
    return Access(level if level in daexconfig.ACCESS else "off",
                  respond="all" if rules.get("respond") == "all" else "mention",
                  memory="channel" if rules.get("memory") == "channel" else "server",
                  project=str(rules.get("project") or ""), web=rules.get("web", True) is True,
                  users=tuple(map(str, rules.get("users") or ())), roles=tuple(map(str, rules.get("roles") or ())))


def gate(cfg: dict, place: str) -> Access:
    """The rules a gated session runs under. A place that is no longer `read` leaves its old session
    as closed as it was: no project, no web."""
    now = access(cfg, place)
    return now if now.level == "read" else replace(now, level="read", project="", web=False)


def answers(rules: Access, owner: str, user: str, roles=()) -> bool:
    """Whether this person is answered there."""
    if rules.level == "off":
        return False
    if owner and user == owner:
        return True
    if rules.level == "full":  # what is said there has the owner's permissions
        return False
    return not (rules.users or rules.roles) or user in rules.users or bool(set(roles) & set(rules.roles))


def root(rules: Access) -> str:
    """The folder of the project a gated session can read; "" for none. Never a whole home folder."""
    found = projects.find(rules.project) if rules.project else None
    if not found or not Path(found.root).is_dir() or projects.is_home(found.root) or projects.is_home(found.root, above=True):
        return ""
    return found.root


def store(place: str, rules: Access) -> Path:
    """The database of what a gated session learns: never the user's own memory.db."""
    ids = parse(place)
    if ids is None:
        raise ValueError(f"{place!r} is not a place")
    name = (f"dm-{ids['user']}" if ids["user"] else
            f"channel-{ids['channel']}" if rules.memory == "channel" else f"server-{ids['server']}")
    return state_dir() / "discord" / f"{name}.db"


def stores(place: str) -> list[Path]:
    """Every database it may have written to, however it was set up at the time."""
    return list(dict.fromkeys(store(place, Access(memory=m)) for m in ("server", "channel")))
