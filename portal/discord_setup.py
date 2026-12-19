"""daex portal discord: make the bot, say where it answers, and keep it running with the Portal.

    daex portal discord                    set it up, or say how it stands once it is
    daex portal discord setup              go through it again
    daex portal discord status             the bot, its service, and what each place gets
    daex portal discord channels           tick the channels he answers in, on a list
    daex portal discord allow [CHANNEL]    answer in a channel (a link, an id, or pick one), read only
          [--access read|full] [--respond mention|all] [--memory server|channel]
          [--project NAME] [--web yes|no] [--user ID ...] [--role ID ...]
    daex portal discord deny CHANNEL       stop answering there
    daex portal discord dm full|read|off   what your direct messages get
    daex portal discord owner ID           whose they are: your own user id
    daex portal discord token              another token
    daex portal discord remove             forget the token, and take its service away
    daex portal discord run                the bot itself, here in the terminal

The config keeps all of it under `discord` (docs/discord.md); a change holds within seconds.
"""

import argparse
import asyncio
import getpass
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import daexconfig
import projects

from . import discord_api as api
from . import menu, places
from .config import REPO, state_dir
from .discord_api import DiscordError, Rest

PORTAL_UNIT = "daex-portal.service"
UNIT_NAME = "daex-discord.service"
# It starts with the Portal, and stops and restarts with it (PartOf).
UNIT = f"""[Unit]
Description=DAEX on Discord: speaks for the Portal there
PartOf={PORTAL_UNIT}
After={PORTAL_UNIT} network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={{repo}}
ExecStart={{python}} -m portal discord run
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=on-failure
RestartSec=5
RestartPreventExitStatus=78

[Install]
WantedBy={PORTAL_UNIT}
"""
SITE = "https://discord.com/developers/applications"
# View Channels, Send Messages, Read Message History, Send Messages in Threads: what it needs, and no more.
PERMISSIONS = 1 << 10 | 1 << 11 | 1 << 16 | 1 << 38
TEXT_CHANNELS = {0: "", 5: "announcements", 2: "voice chat", 13: "stage chat", 15: "forum", 16: "media"}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="daex portal discord", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action")
    setup = sub.add_parser("setup")
    setup.add_argument("--no-service", action="store_true", help="do not add it to systemd")
    sub.add_parser("status")
    sub.add_parser("channels")
    allow = sub.add_parser("allow")
    allow.add_argument("channel", nargs="?", help="a channel's link or id; left out: pick one")
    allow.add_argument("--access", choices=("read", "full"))
    allow.add_argument("--respond", choices=("mention", "all"))
    allow.add_argument("--memory", choices=("server", "channel"))
    allow.add_argument("--project", help="the one project people there can ask about; none for none")
    allow.add_argument("--web", choices=("yes", "no"))
    allow.add_argument("--user", action="append", help="answer only this user id (again for more)")
    allow.add_argument("--role", action="append", help="answer only who has this role id (again for more)")
    allow.add_argument("--yes", action="store_true", help="do not ask before giving a channel full access")
    sub.add_parser("deny").add_argument("channel", help="its link or id")
    sub.add_parser("dm").add_argument("access", choices=("full", "read", "off"))
    sub.add_parser("owner").add_argument("id")
    sub.add_parser("token")
    sub.add_parser("remove")
    run = sub.add_parser("run")
    run.add_argument("--parent", type=int, default=0, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    cfg = daexconfig.load()
    action = args.action or ("status" if cfg["discord"]["token"] else "setup")
    try:
        return {"setup": lambda: setup_(getattr(args, "no_service", False)), "status": lambda: status(cfg), "allow": lambda: allow_(cfg, args), "channels": lambda: channels(cfg),
                "deny": lambda: deny(cfg, args.channel), "dm": lambda: dm(cfg, args.access), "owner": lambda: owner(cfg, args.id),
                "token": lambda: token(cfg), "remove": lambda: remove(cfg), "run": lambda: run_(args.parent)}[action]()
    except DiscordError as exc:
        return no(str(exc))
    except (KeyboardInterrupt, EOFError):
        print("\nleft as it was from here on")
        return 1


def run_(parent: int) -> int:
    from . import discord_bot
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return asyncio.run(discord_bot.main(parent))


def no(text: str) -> int:
    print(f"✗ {text}", file=sys.stderr)
    return 1


def ask(question: str, options: tuple[str, ...], default: str) -> str:
    while True:
        said = input(f"{question} [{'/'.join(o.upper() if o == default else o for o in options)}] ").strip().lower() or default
        found = [o for o in options if o.startswith(said)]
        if len(found) == 1:
            return found[0]


def save(cfg: dict) -> int:
    problems = daexconfig.validate(cfg)
    if problems:
        return no("not saved: " + "; ".join(problems))
    daexconfig.save(cfg)
    return 0


def rest_for(cfg: dict) -> Rest:
    key = daexconfig.resolve(cfg["discord"]["token"])
    if not key:
        raise DiscordError("there is no bot yet: daex portal discord sets it up")
    return Rest(key)


# ---------- the bot ----------
def token(cfg: dict) -> int:
    """Ask for the token, try it, and keep it in secrets.json."""
    said = (getpass.getpass("Paste the bot's token (it is not shown): ") if sys.stdin.isatty() else sys.stdin.readline()).strip()
    said = re.sub(r"^Bot\s+", "", said)
    if not said:
        return no("no token given")
    try:
        app = Rest(said).call("GET", "/applications/@me")
    except DiscordError as exc:
        return no("Discord does not know that token. Reset Token on the Bot page gives a new one." if exc.status == 401 else str(exc))
    daexconfig.set_secret("discord", said)
    cfg["discord"]["token"] = "secret:discord"
    if code := save(cfg):
        return code
    print(f"✓ {(app.get('bot') or {}).get('username') or app['name']}; its token is kept in secrets.json")
    if unit_path().exists():  # it may have given up on the old one
        _systemctl("restart", UNIT_NAME)
    return 0


def invite(app: dict) -> str:
    return f"https://discord.com/oauth2/authorize?client_id={app['id']}&scope=bot+applications.commands&permissions={PERMISSIONS}"


def setup_(no_service: bool) -> int:
    cfg = daexconfig.load()
    print("DAEX on Discord\n")
    if not daexconfig.resolve(cfg["discord"]["token"]) or ask("There is a bot already. Keep it?", ("yes", "no"), "yes") == "no":
        print(f"1. Open {SITE}\n"
              "   New Application, give it the name people will see, Create.\n"
              "2. On its Bot page: Reset Token, and copy the token.\n"
              "   (Message Content Intent, on the same page, is only needed to answer without being mentioned.)\n")
        if code := token(cfg):
            return code
    rest = rest_for(cfg)
    app = rest.call("GET", "/applications/@me")
    print("\nServers\n  Let it into one of yours, also if you only want direct messages: Discord lets you write to it once you share one.")
    servers = joined(rest, app)

    print("\nYour direct messages")
    maker = (app.get("team") or {}).get("owner_user_id") or (app.get("owner") or {}).get("id") or ""
    name = (app.get("owner") or {}).get("username")
    now = cfg["discord"]["owner"]
    first = not now
    if first:
        if maker and ask(f"  Is the account that made the bot{f' ({name})' if name and not app.get('team') else ''} yours, the one you will write from?", ("yes", "no"), "yes") == "yes":
            now = maker
        else:
            print("  Your user id: in Discord, Settings, Advanced, Developer Mode; then right-click your name, Copy User ID.")
            now = input("  Your user id: ").strip()
    cfg["discord"]["owner"] = now
    level = menu.one("  What should they get?", [
        menu.Row("full", "your own Icarus: projects, memory, agents, approvals. So does whoever gets into your Discord account"),
        menu.Row("read", "he only looks things up, and knows nothing of you"),
        menu.Row("off", "no answer")], cfg["discord"]["dm"] if not first else "full")
    if level is None:
        print(f"  They stay as they were: {cfg['discord']['dm']}")
    cfg["discord"]["dm"] = level or cfg["discord"]["dm"]
    if code := save(cfg):
        return code

    if servers:
        print("\nChannels\n  There he is read only, remembers only what he is told there, and answers when mentioned.")
        if code := tick(cfg, rest, servers):
            return code
        print("  Change them with daex portal discord channels; a project, roles and more: daex portal discord allow --help")

    print()
    if not no_service:
        install()
    print("\nWrite to him, or mention him. In Discord /help lists the commands; here daex portal discord status says how things stand.")
    return 0


def joined(rest: Rest, app: dict) -> list[dict]:
    """The servers it is in, once the user is done letting it into them."""
    print(f"  {invite(app)}\n")
    while True:
        servers = servers_of(rest)
        where = f"It is in {', '.join(menu.clean(s['name']) for s in servers)}." if servers else "It is in no server yet: open the link above."
        go, look = menu.Row("Go on" if servers else "Go on without one", value="go"), menu.Row("Look again", "once you have let it into one" if not servers else "after letting it into another", "look")
        if menu.one(f"  {where}", [go, look] if servers else [look, go], "go" if servers else "look") != "look":
            return servers


def remove(cfg: dict) -> int:
    path = unit_path()
    if path.exists():
        _systemctl("disable", "--now", UNIT_NAME)
    daexconfig.set_secret("discord", None)
    cfg["discord"]["token"] = ""
    if code := save(cfg):
        return code
    print(f"✓ the bot is off, and its token forgotten. The channels stay in the config, what was learned there in {state_dir() / 'discord'}.\n"
          f"  The bot itself is deleted at {SITE}")
    if path.exists():  # last: while it is there the Portal does not start a bot of its own
        path.unlink()
        _systemctl("daemon-reload")
    return 0


# ---------- who, and where ----------
def owner(cfg: dict, user: str) -> int:
    cfg["discord"]["owner"] = user
    if code := save(cfg):
        return code
    print(f"✓ {user} is the owner: the only one answered in direct messages and in places with full access")
    return 0


def dm(cfg: dict, level: str) -> int:
    if level != "off" and not cfg["discord"]["owner"]:
        return no("say who you are first: daex portal discord owner YOUR_USER_ID")
    cfg["discord"]["dm"] = level
    if code := save(cfg):
        return code
    print(f"✓ your direct messages: {level}")
    return 0


def servers_of(rest: Rest) -> list[dict]:
    return sorted(rest.call("GET", "/users/@me/guilds"), key=lambda s: s["name"].lower())


def channels_of(rest: Rest, servers: list[dict]) -> list[tuple[dict, str]]:
    """Every channel of those servers where he could answer, in Discord's own order, with a note on each."""
    found = []
    for server in servers:
        try:
            listed = rest.call("GET", f"/guilds/{server['id']}/channels")
        except DiscordError as exc:
            print(f"! the channels of {menu.clean(server['name'])} could not be read: {exc}")
            continue
        sections = {c["id"]: c for c in listed if c["type"] == 4}

        def order(c: dict) -> tuple:
            section = sections.get(c.get("parent_id"))
            return (section is not None, section.get("position", 0) if section else 0, c.get("parent_id") or "",
                    c["type"] in (2, 13), c.get("position", 0), c["name"])
        for c in sorted((c for c in listed if c["type"] in TEXT_CHANNELS), key=order):
            notes = [(sections.get(c.get("parent_id")) or {}).get("name"), TEXT_CHANNELS[c["type"]]]
            found.append(({"server": server["id"], "server_name": server["name"], "channel": c["id"], "name": c["name"]},
                          " · ".join(n for n in notes if n)))
    return found


def pick(rest: Rest) -> dict | None:
    """One channel, chosen from those of the servers the bot is in."""
    found = channels_of(rest, servers_of(rest))
    if not found:
        print("  It sees no channel yet. Let it into a server first: daex portal discord status has the link.")
        return None
    at = menu.one("Which channel?", [menu.Row(f"#{at['name']}", note, i, at["server_name"]) for i, (at, note) in enumerate(found)])
    return None if at is None else found[at][0]


def tick(cfg: dict, rest: Rest, servers: list[dict]) -> int:
    """The channels he answers in, ticked on a list. Those that stay ticked keep their rules."""
    found = channels_of(rest, servers)
    if not found:
        print("  It sees no channel yet.")
        return 0
    rules = [places.access(cfg, f"discord:server:{at['server']}:{at['channel']}") for at, _ in found]
    before = {i for i, r in enumerate(rules) if r.level != "off"}
    rows = [menu.Row(f"#{at['name']}", " · ".join(x for x in (note, "full access, for you alone" if r.level == "full" else "") if x), i, at["server_name"])
            for i, ((at, note), r) in enumerate(zip(found, rules))]
    after = menu.many("Which channels should he answer in?", rows, before)
    if after is None:
        print("  The channels stay as they were.")
        return 0
    for i in before ^ after:
        at = found[i][0]
        if i in after:
            add(cfg, at, {"access": "read"})
        else:
            drop(cfg, at["server"], at["channel"])
    if before != after and (code := save(cfg)):
        return code
    for i in sorted(after | before):
        at = found[i][0]
        print(f"  {'✓' if i in after else '-'} #{menu.clean(at['name'])} in {menu.clean(at['server_name'])}"
              + (": no longer" if i not in after else "" if i in before else ": new"))
    if not after:
        print("  He answers in no channel.")
    return 0


def channels(cfg: dict) -> int:
    rest = rest_for(cfg)
    servers = servers_of(rest)
    if not servers:
        return no(f"it is in no server yet. This lets it into one: {invite(rest.call('GET', '/applications/@me'))}")
    return tick(cfg, rest, servers)


def channel_id(text: str) -> str:
    found = re.fullmatch(r"(?:https://(?:\w+\.)?discord(?:app)?\.com/channels/\d+/)?(\d+)(?:/\d+)?|<#(\d+)>", text.strip())
    return (found[1] or found[2]) if found else ""


def find(rest: Rest, text: str) -> dict:
    cid = channel_id(text)
    if not cid:
        raise DiscordError(f"{text} is not a channel: right-click it in Discord, Copy Link")
    at = rest.call("GET", f"/channels/{cid}")
    if at.get("type") in (10, 11, 12):  # a thread has its channel's rules
        at = rest.call("GET", f"/channels/{at['parent_id']}")
    if not at.get("guild_id"):
        raise DiscordError("that is a direct message: daex portal discord dm")
    server = rest.call("GET", f"/guilds/{at['guild_id']}")
    return {"server": server["id"], "server_name": server["name"], "channel": at["id"], "name": at["name"]}


def add(cfg: dict, at: dict, rules: dict) -> None:
    server = cfg["discord"]["servers"].setdefault(at["server"], {})
    server["name"] = at["server_name"]
    channel = server.setdefault("channels", {}).setdefault(at["channel"], {})
    channel.update(name=at["name"], **rules)


def drop(cfg: dict, server: str, channel: str) -> None:
    """Answer nobody there any more."""
    listed = cfg["discord"]["servers"][server].setdefault("channels", {})
    if "*" in listed:  # taken off the list it would fall under that
        listed.setdefault(channel, {})["access"] = "off"
    else:
        listed.pop(channel, None)


def allow_(cfg: dict, args) -> int:
    rules: dict = {k: getattr(args, k) for k in ("respond", "memory") if getattr(args, k)}
    if args.web:
        rules["web"] = args.web == "yes"
    if args.user is not None:
        rules["users"] = args.user
    if args.role is not None:
        rules["roles"] = args.role
    if args.project is not None:
        found = projects.find(args.project) if args.project != "none" else None
        if args.project != "none" and not found:
            return no(f"there is no project called {args.project}: daex portal projects lists them")
        rules["project"] = found.name if found else ""
        if found and not places.root(places.Access("read", project=found.name)):
            return no(f"{found.name} is your home folder, or is gone: a server cannot be given that")
    rest = rest_for(cfg)
    at = find(rest, args.channel) if args.channel else pick(rest)
    if at is None:
        return 1
    had = ((cfg["discord"]["servers"].get(at["server"]) or {}).get("channels") or {}).get(at["channel"]) or {}
    rules["access"] = args.access or (had.get("access") if had.get("access") in ("read", "full") else "read")
    if rules["access"] == "full" and had.get("access") != "full":
        if not cfg["discord"]["owner"]:
            return no("say who you are first: daex portal discord owner YOUR_USER_ID")
        print(f"Full access in #{at['name']}: he answers only you there, but everyone who can read the channel sees what he\n"
              "says, from your projects, his memory of you, and the changes he asks you to approve.")
        if not args.yes and ask("Go on?", ("yes", "no"), "no") == "no":
            return 1
    add(cfg, at, rules)
    if code := save(cfg):
        return code
    print(f"✓ #{at['name']} in {at['server_name']}: {told(places.access(cfg, 'discord:server:{server}:{channel}'.format(**at)))}")
    if rules.get("respond") == "all":
        from .discord_bot import reads_all
        if not reads_all(rest.call("GET", "/applications/@me")):
            print(f"! Turn on Message Content Intent for that: {SITE}, Bot. Until then he answers when mentioned. Then: daex restart")
    return 0


def deny(cfg: dict, text: str) -> int:
    cid = channel_id(text)
    for sid, server in cfg["discord"]["servers"].items():
        if cid in (listed := server.get("channels") or {}):
            name = listed[cid].get("name", cid)
            drop(cfg, sid, cid)
            if code := save(cfg):
                return code
            print(f"✓ nobody is answered in #{name} any more")
            return 0
    return no(f"{text} is not one of his channels (daex portal discord status)")


def told(rules: places.Access) -> str:
    if rules.level == "off":
        return "off"
    if rules.level == "full":
        return "full, for you alone"
    who = f"{len(rules.users)} user(s) and {len(rules.roles)} role(s)" if rules.users or rules.roles else "anyone there"
    return ", ".join(["read only", f"answers {who}" + ("" if rules.respond == "all" else " when mentioned"), f"memory of this {rules.memory}",
                      f"project {rules.project}" if rules.project else "no project", "web" if rules.web else "no web"])


def status(cfg: dict) -> int:
    discord = cfg["discord"]
    if not discord["token"]:
        print("no bot yet: daex portal discord sets it up")
        return 1
    code = 0
    try:
        app = rest_for(cfg).call("GET", "/applications/@me")
        print(f"✓ {(app.get('bot') or {}).get('username') or app['name']}\n  to let it into a server: {invite(app)}")
    except DiscordError as exc:
        code = no(api.FATAL[4004] if exc.status == 401 else str(exc))
    state = unit_state()
    print(f"{'✓' if state == 'active' else '!'} " + {
        "active": f"it runs with the Portal ({UNIT_NAME})", "none": "it has no service: the Portal starts it itself",
    }.get(state, f"its service is {state}: journalctl --user -u {UNIT_NAME}, then daex restart"))
    print(f"  your direct messages: {told(places.access(cfg, 'discord:dm:' + discord['owner'])) if discord['owner'] else 'off, as no owner is set'}")
    for sid, server in discord["servers"].items():
        print(f"  {server.get('name') or sid}")
        for cid, rules in (server.get("channels") or {}).items():
            shown = told(places.access(cfg, f"discord:server:{sid}:{cid if cid != '*' else '0'}"))
            print(f"    {'every other channel' if cid == '*' else '#' + (rules.get('name') or cid)}: {shown}")
    return code


# ---------- its service ----------
def unit_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user" / UNIT_NAME


def unit_text() -> str:
    return UNIT.format(repo=REPO, python=sys.executable)


def _systemctl(*args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None


def unit_state() -> str:
    """active, or what systemd calls it; none without a unit."""
    if not unit_path().exists():
        return "none"
    out = _systemctl("is-active", UNIT_NAME)
    return (out.stdout.strip() if out else "") or "unknown"


def install() -> bool:
    """Add it to systemd, tied to the Portal's unit. Without either, the Portal runs it (server.keep_bot)."""
    found = _systemctl("show", PORTAL_UNIT, "-p", "LoadState")
    if found is None or found.returncode or "LoadState=loaded" not in found.stdout:
        print("! The Portal is not a systemd unit here, so it starts the bot itself: daex restart, once.")
        return False
    path = unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(unit_text())
    _systemctl("daemon-reload")
    _systemctl("enable", UNIT_NAME)
    out = _systemctl("restart", UNIT_NAME)
    if out is None or out.returncode:
        print(f"! {UNIT_NAME} did not start: {out.stderr.strip() if out else 'systemd did not answer'}")
        return False
    print(f"✓ {UNIT_NAME} is on: it starts, stops and restarts with the Portal")
    return True


def refresh_unit() -> bool:
    """After an update: the unit names this checkout and this python. True if it was rewritten."""
    path = unit_path()
    if not path.exists() or path.read_text() == unit_text():
        return False
    path.write_text(unit_text())
    _systemctl("daemon-reload")
    return True
