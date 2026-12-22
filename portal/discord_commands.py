"""The TUI's slash commands, on Discord: what each is called there, and what it does.

Where the TUI opens a list, a command given without its option answers with one to pick from. In a
place that may only read there are /new, /stop, /status and /help; the others are the owner's, in
places with full access. /theme, /view, /copy, /settings, /setup and /exit are about the terminal
itself and stay there.
"""

import asyncio
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import events
import leads

from . import places
from .config import REPO
from .discord_api import EPHEMERAL, split
from .discord_bot import NO_PINGS, Bot, Chat, Lost, plain, portal_get

log = logging.getLogger("discord")
TEXT = 3  # Discord's number for an option that takes text
MODERATES = 1 << 3 | 1 << 13  # Administrator, Manage Messages
MOST_CHOICES = 25  # of a menu, or of an option
STARTING = 150.0  # seconds: an agent copies the project first
MODES = {"read": "read only: changes and commands are refused", "ask": "every change and command asks you",
         "auto": "harmless changes and commands go ahead; risky ones ask"}
DEVICE_DO = {"allow": "let it chat and read", "approve": "let it answer approvals too", "read": "only read", "remove": "remove it, or turn it away"}


class Pick:
    """An answer with a menu: the one picked is given to the same command, as `option`."""

    def __init__(self, text: str, option: str, choices: list[tuple[str, str, str]]):
        self.text, self.option, self.choices = text, option, choices  # (value, name, what it is)


# name: (what it does, its options as (name, what it is, fixed choices), whether anybody may use it where he answers)
COMMANDS: dict[str, tuple[str, list[tuple], bool]] = {
    "new": ("start another conversation", [], True),
    "stop": ("end the answer that is under way", [], True),
    "status": ("how things are: what he may do here, the model, the context", [], True),
    "help": ("what you can do here", [], True),
    "resume": ("go to another of your sessions", [("session", "part of its name", None)], False),
    "rename": ("call this session something else", [("name", "its new name", None)], False),
    "back": ("from an agent's session to the chat it came from", [], False),
    "team": ("what the agents on this project say to each other, or tell one something",
             [("to", "an agent's name, or icarus", None), ("say", "what to tell it", None)], False),
    "agent": ("hand a task to another agent", [("agent", "which one", None), ("task", "all it needs to know", None)], False),
    "lead": ("give a feature to a lead, who splits it up",
             [("lead", "its name: what it looks after, such as backend", None), ("task", "what is to be built", None)], False),
    "budget": ("what agents may use before you are asked", [("limit", "2h, 20 turns, 500k tokens, $5, or off", None)], False),
    "land": ("bring this agent's work into your branch", [], False),
    "project": ("open one of your projects", [("project", "its name, or none", None)], False),
    "model": ("what he, the worker and the leads think with",
              [("model", "its name", None), ("role", "whose (main if left out)", {"main": "Icarus", "worker": "DAEX's own worker", "lead": "leads"})], False),
    "mode": ("read only, ask first, or auto", [("mode", "from now on", MODES)], False),
    "devices": ("what your phone and others may do",
                [("device", "its name", None), ("do", "what to change", DEVICE_DO)], False),
    "usage": ("tokens used: this chat, its agents, today, the week", [], False),
}
IN_TERMINAL = "/theme, /view, /copy, /settings, /setup and /exit are about the terminal, and stay there."


def definitions(full_in_servers: bool) -> list[dict]:
    """For Discord. The owner's commands are only offered in servers if one of its channels has full access."""
    out = []
    for name, (does, options, anybody) in COMMANDS.items():
        out.append({"name": name, "description": does[:100], "type": 1, "integration_types": [0],
                    "contexts": [0, 1] if anybody or full_in_servers else [1],
                    "options": [{"type": TEXT, "name": option, "description": what, "required": False,
                                 **({"choices": [{"name": f"{value}: {says}"[:100], "value": value} for value, says in fixed.items()]} if fixed else {})}
                                for option, what, fixed in options]})
    return out


# ---------- from Discord ----------
async def interaction(bot: Bot, d: dict) -> None:
    """A command, a button or a choice from a menu. Discord wants a word within three seconds."""
    user = d.get("user") or (d.get("member") or {}).get("user") or {}
    server, channel, data = d.get("guild_id"), d.get("channel") or {}, d.get("data") or {}
    place = await bot.place_of(server, d["channel_id"], user["id"], channel)
    rules, owner = bot.rules(place), bot.owner()
    pressed = d["type"] == 3
    action, _, rest = str(data.get("custom_id") or "").partition(":")
    name = rest.split(":")[0] if pressed and action == "pick" else "" if pressed else str(data.get("name"))
    anybody = name in COMMANDS and COMMANDS[name][2]
    member = d.get("member") or {}
    refused = ("" if places.answers(rules, owner, user["id"], member.get("roles") or ()) and (anybody or (rules.level == "full" and user["id"] == owner))
               else "Nobody is answered in this place." if rules.level == "off"
               else "That needs full access, which this place does not have. /help says what works here." if user["id"] == owner
               else "You may not do that here.")
    if d["type"] not in (2, 3):
        return
    if refused:
        return await _callback(bot, d, 4, {"content": refused, "flags": EPHEMERAL})
    chat = bot.chat(place, d["channel_id"])
    chat.channel = d["channel_id"]
    if pressed and action == "approve":
        await _callback(bot, d, 6)
        return await _approve(bot, chat, d, rest)
    if pressed:  # the menu gives way to the answer
        await _callback(bot, d, 7, {"content": "…", "components": []})
        option = rest.split(":")[1]
        given = {option: (data.get("values") or [""])[0], **dict(p.split("=", 1) for p in rest.split(":")[2:] if "=" in p)}
    else:
        quiet = bool(server) and name != "new"  # a channel sees when its conversation starts over
        await _callback(bot, d, 5, {"flags": EPHEMERAL} if quiet else {})
        given = {o["name"]: str(o.get("value") or "").strip() for o in data.get("options") or []}
    moderates = user["id"] == owner or bool(int(member.get("permissions") or 0) & MODERATES)
    try:
        answer = await Doing(bot, chat, rules, user["id"], moderates).run(name, given)
    except Lost as exc:
        answer = f"⚠️ {exc if rules.level == 'full' else 'Not possible right now.'}"
    except Exception:
        log.exception("/%s failed", name)
        answer = "⚠️ That failed. The bot's log on the machine says why."
    await _answer(bot, d, name, given, answer)


async def _callback(bot: Bot, d: dict, kind: int, data: dict | None = None) -> None:
    await bot.rest("POST", f"/interactions/{d['id']}/{d['token']}/callback",
                   {"type": kind, **({"data": {**data, "allowed_mentions": NO_PINGS}} if data is not None else {})}, auth=False)


async def _answer(bot: Bot, d: dict, name: str, given: dict, answer: "str | Pick") -> None:
    body: dict = {"components": []}
    if isinstance(answer, Pick):
        kept = "".join(f":{k}={v}" for k, v in given.items() if k == "role" and v)
        shown = answer.choices[:MOST_CHOICES]
        more = f"\n-# {len(answer.choices) - len(shown)} more: name one, /{name} {answer.option}:…" if len(answer.choices) > len(shown) else ""
        parts = [answer.text + more]
        body["components"] = [{"type": 1, "components": [{
            "type": 3, "custom_id": f"pick:{name}:{answer.option}{kept}", "options": [
                {"value": value[:100], "label": label[:100] or "?", **({"description": says[:100]} if says else {})} for value, label, says in shown]}]}]
    else:
        parts = split(answer) or ["Done."]
    hook = f"/webhooks/{bot.app}/{d['token']}"
    await bot.rest("PATCH", f"{hook}/messages/@original", {**body, "content": parts[0], "allowed_mentions": NO_PINGS}, auth=False)
    for part in parts[1:4]:
        await bot.rest("POST", hook, {"content": part, "allowed_mentions": NO_PINGS, "flags": EPHEMERAL if d.get("guild_id") else 0}, auth=False)


async def _approve(bot: Bot, chat: Chat, d: dict, rest: str) -> None:
    answer, _, request = rest.partition(":")
    data: dict = {"id": request, "decision": "deny" if answer == "deny" else "approve"}
    if answer == "always":
        data["always"] = True
    if answer in ("agent", "team"):
        data["scope"] = answer

    def settles(e: dict) -> bool:
        return (e["type"] == events.APPROVAL_DECISION and e["data"]["id"] == request) or (e["type"] == events.ERROR and e["data"].get("turn") is None)

    try:
        got = await chat.tell(events.APPROVAL_DECISION, data, settles, 15)
        problem = str(got["data"].get("message")) if got and got["type"] == events.ERROR else "" if got else "no answer came back"
    except Lost as exc:
        problem = str(exc)
    if problem:  # it is no longer asked, or is not ours to answer
        known = chat.cards.get(request)
        text = known[2] if known else d["message"]["content"].split("\n")[0]
        await bot.rest("PATCH", f"/channels/{d['channel_id']}/messages/{d['message']['id']}",
                       {"content": f"{text}\n⚠️ {problem[:300]}.", **({"components": []} if "not waiting" in problem or "already" in problem else {})})


def error_or(*kinds: str):
    return lambda e: e["type"] in kinds or (e["type"] == events.ERROR and e["data"].get("turn") is None)


def said(event: dict | None, otherwise: str) -> str:
    """What the Portal answered, in its words."""
    if event is None:
        return otherwise
    data = event["data"]
    return f"⚠️ {data.get('message')}" if event["type"] == events.ERROR else str(data.get("text") or otherwise)


# ---------- the commands ----------
class Doing:
    """One use of a command. Each gives what to answer: text, or a Pick."""

    def __init__(self, bot: Bot, chat: Chat, rules: places.Access, user: str, moderates: bool):
        self.bot, self.chat, self.rules, self.user, self.moderates = bot, chat, rules, user, moderates

    async def run(self, name: str, given: dict[str, str]) -> "str | Pick":
        return await getattr(self, f"do_{name}")(**{k: v for k, v in given.items() if v})

    async def _portal(self, path: str) -> dict:
        try:
            return await asyncio.to_thread(portal_get, path)
        except (OSError, ValueError) as exc:
            raise Lost("DAEX is not running on its machine.") from exc

    async def _sessions(self) -> list[dict]:
        return (await self._portal("/v1/sessions"))["sessions"]

    # ---- for anybody who is answered ----
    async def do_new(self) -> str:
        if self.rules.level == "full":
            left = bool(self.chat.busy)
            await self.chat.follow("")
            return "A new session. " + ("The last one is still working: " if left else "The last one is kept: ") + "/resume goes back to it."
        if not self.moderates:
            return "Only a moderator can start the conversation over: it is everybody's here."
        got = await self.chat.tell(events.SESSION_NEW, {}, error_or(events.SESSION_RESET), 20)
        return said(got, "The conversation starts over once the answer under way is done.") if got is None or got["type"] == events.ERROR \
            else "A fresh conversation. What was noted here is kept."

    async def do_stop(self) -> str:
        await self.chat.ready()
        own = [t for t, asked in self.chat.turns.items() if asked[2] == self.user]
        turns = sorted(self.chat.busy) if self.rules.level == "full" else sorted(self.chat.turns) if self.moderates else own
        if not turns:
            return "Nothing is being answered." if not self.chat.busy else "What is being answered is not yours to stop."
        for turn in reversed(turns):  # those that wait first, or they would begin
            await self.chat.send(events.TURN_CONTROL, action="stop", turn=turn)
        return "Stopping."

    async def do_status(self) -> str:
        await self.chat.ready()
        chat, hello, rules = self.chat, self.chat.hello, self.rules
        at = "answering" if chat.busy else "ready"
        if rules.level != "full":
            learned = "this server's channels" if rules.memory == "server" else "this channel"
            return "\n".join([
                f"**Read only**, {at}. I look things up, and cannot change or run anything.",
                f"What I know here is what {learned} told me, and nothing of the person who runs me.",
                f"Project: {hello.get('project') or 'none'} · web: {'yes' if rules.web else 'no'} · answers {'every message' if rules.respond == 'all' else 'when mentioned'}"])
        model, context = hello.get("model") or {}, hello.get("context") or {}
        row = next((s for s in await self._sessions() if s["session"] == chat.session), {})
        health = await self._portal("/v1/health")
        return "\n".join(filter(None, [
            f"**{plain(row.get('title') or 'A new session', 80)}**" + (f" ({row['name']}, an agent)" if row.get("agent") else ""),
            f"{at[0].upper() + at[1:]}" + (f": {plain(row['doing'], 100)}" if row.get("doing") else "") + f" · mode {hello.get('mode')}",
            f"Project: {hello.get('project') or 'none'}",
            f"Model: {model.get('model') or '?'} on {model.get('provider') or '?'}" + ("" if model.get("local", True) else ", hosted"),
            f"Context: {context['tokens']:,} of {context['budget']:,} tokens" if context else f"Context: {hello.get('budget') or 0:,} tokens at most",
            f"Waits for you: {plain(row['waiting'], 200)}" if row.get("waiting") else "",
            f"The Portal started {ago(health['started'])}."]))

    async def do_help(self) -> str:
        full = self.rules.level == "full"
        lines = [f"`/{name}` {does}" for name, (does, _, anybody) in COMMANDS.items() if anybody or full]
        how = "Just write." if self.chat.place.startswith("discord:dm:") or self.rules.respond == "all" else "Mention me, or reply to me."
        return f"{how}\n" + "\n".join(lines) + (f"\n-# {IN_TERMINAL}" if full else "")

    # ---- the owner's ----
    async def do_resume(self, session: str = "") -> "str | Pick":
        rows = [s for s in await self._sessions() if s["session"] != self.chat.session and (s["title"] or s["busy"])]
        if session:
            found = [s for s in rows if s["session"] == session] or [s for s in rows if session.lower() in s["title"].lower()]
            if len(found) == 1:
                await self.chat.follow(found[0]["session"])
                note = " It is a server's: it can only be asked things." if found[0].get("place") else ""
                return f"You are in **{plain(found[0]['title'] or 'a session', 80)}**{', which is at work' if found[0]['busy'] else ''}.{note}"
            rows = found or rows
        if not rows:
            return "There is no other session."
        return Pick("Which session?" if not session else "Which one?", "session", [
            (s["session"], plain(s["title"] or "(no name)", 90),
             " · ".join(filter(None, [s["name"] if s["agent"] else "", s["project"], "at work" if s["busy"] else "", ago(s["active"])]))) for s in rows])

    async def do_rename(self, name: str = "") -> str:
        if not name:
            return "Say what to call it: `/rename name:…`"
        got = await self.chat.tell(events.SESSION_RENAME, {"session": self.chat.session, "title": name}, error_or(), 1)
        return said(got, f"This session is “{plain(name, 80)}” now.")

    async def do_back(self) -> str:
        await self.chat.ready()
        parent = self.chat.hello.get("parent")
        if not parent:
            return "This session was not started from another one."
        await self.chat.follow(parent)
        return "Back in the chat it was started from."

    async def do_team(self, to: str = "", say: str = "") -> str:
        await self.chat.ready()
        if not self.chat.hello.get("project"):
            return "No project is open: /project opens one, and its team's chat comes with it."
        if say:
            got = await self.chat.tell(events.TEAM_SAY, {"to": to or "icarus", "text": say}, error_or(events.WORKER_STATUS), 3)
            return said(got, f"Told {plain(to or 'icarus', 60)}.")
        lines: list[dict] = []

        def hears(e: dict) -> bool:
            if e["type"] == events.TEAM_MESSAGE:
                lines.append(e["data"])
            return False

        await self.chat.tell(events.TEAM_OPEN, {}, hears, 1.5)
        await self.chat.send(events.TEAM_OPEN, open=False)
        if not lines:
            return "Nothing has been said on this project's channel yet."
        return "\n".join(f"**{plain(m['from']['name'], 40)}** → {plain(m['to']['name'], 40)}: {plain(m['text'], 250)}" for m in lines[-12:])

    async def do_agent(self, agent: str = "", task: str = "") -> str:
        await self.chat.ready()
        have = [a for a in self.chat.hello.get("agents") or [] if a["installed"]]
        if not have:
            return "No agent is installed yet: `daex agent list` on the machine."
        if not agent or not task:
            return "Say which, and what it should do: `/agent agent:… task:…`\n" + "\n".join(f"`{a['name']}` {a['title']}" for a in have)
        got = await self.chat.tell(events.WORKER_START, {"agent": agent, "task": task}, error_or(events.WORKER_STATUS), STARTING)
        return said(got, f"{agent} has not started yet.")

    async def do_lead(self, lead: str = "", task: str = "") -> str:
        await self.chat.ready()
        if not lead or not task:
            root = self.chat.hello.get("root")
            known = leads.names(Path(root)) if root else []
            return "Say who, and what is to be built: `/lead lead:… task:…`" + (f"\nThese know this project: {', '.join(known)}." if known else "")
        got = await self.chat.tell(events.WORKER_START, {"lead": lead, "task": task}, error_or(events.WORKER_STATUS), STARTING)
        return said(got, f"{lead} has not started yet.")

    async def do_budget(self, limit: str = "") -> str:
        return said(await self.chat.tell(events.BUDGET_SET, {"limit": limit} if limit else {}, error_or(events.WORKER_STATUS), 10), "No answer came back.")

    async def do_land(self) -> str:
        await self.chat.ready()
        if not self.chat.hello.get("agent"):
            return "Go to an agent's session first (/resume): /land brings its work into your branch."
        return said(await self.chat.tell(events.WORKER_LAND, {}, error_or(events.WORKER_STATUS), STARTING), "It is still being landed.")

    async def do_project(self, project: str = "") -> "str | Pick":
        await self.chat.ready()
        listed = self.chat.hello.get("projects") or []
        if not project:
            if not listed:
                return "There are no projects yet: `daex portal projects add FOLDER` on the machine."
            return Pick(f"Open now: {self.chat.hello.get('project') or 'none'}.", "project",
                        [*((p["name"], p["name"], p["root"]) for p in listed), ("none", "none", "put the open one away")])
        got = await self.chat.tell(events.PROJECT_OPEN, {"project": None if project.lower() == "none" else project}, error_or(events.SESSION_PROJECT), 20)
        if got is None or got["type"] == events.ERROR:
            return said(got, "It opens once the answer under way is done.")
        return f"{got['data']['project']} is open." if got["data"].get("project") else "No project is open now."

    async def do_mode(self, mode: str = "") -> "str | Pick":
        await self.chat.ready()
        if not mode:
            return Pick(f"The mode is **{self.chat.hello.get('mode')}**.", "mode", [(m, m, does) for m, does in MODES.items()])
        got = await self.chat.tell(events.MODE_SET, {"mode": mode.lower()}, error_or(events.SESSION_MODE), 10)
        if got is None or got["type"] == events.ERROR:
            return said(got, "No answer came back.")
        return f"**{got['data']['mode']}**: {MODES[got['data']['mode']]}."

    async def do_model(self, model: str = "", role: str = "main") -> "str | Pick":
        found = await self._daex("config", "models", "--json")
        now = (found.get("roles") or {}).get(role) or {}
        offered = [(p["provider"], m) for p in found["providers"] for m in p["models"]]
        if model:
            if role != "main" and model.strip().lower() in ("same", "main"):
                return await self._use("main", "", role)
            if tuple(model.split("/", 1)) in offered:  # picked from the menu
                return await self._use(*model.split("/", 1), role)
            fits = [o for o in offered if o[1].lower() == model.lower()] or [o for o in offered if model.lower() in o[1].lower()]
            if len(fits) == 1:
                return await self._use(*fits[0], role)
            offered = fits or offered
        if not offered:
            return "No provider could be asked: `daex doctor` on the machine says why."
        offered.sort(key=lambda o: (o[0] != now.get("provider"), o[0]))  # the provider in use first
        text = f"{role} runs on {now.get('model') or ('the main model' if role != 'main' else 'nothing yet')}, in every session."
        return Pick(text, "model", [*([("same", "same as main", "")] if role != "main" else []),
                                    *((f"{p}/{m}", m, p) for p, m in offered if len(p) + len(m) < 100)])

    async def _use(self, provider: str, model: str, role: str) -> str:
        got = await self._daex("config", "use", provider, *([model] if model else []), "--role", role, "--json")
        return f"⚠️ Not switched: {got.get('problem')}" if not got.get("ok") else f"{role} runs on {model or 'the main model'} from the next question on, in every session."

    @staticmethod
    async def _daex(*args: str) -> dict:
        """`daex ... --json`, as the TUI asks it."""
        import subprocess
        no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        proc = await asyncio.create_subprocess_exec(sys.executable, str(REPO / "daexcli.py"), *args, cwd=REPO,
                                                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **no_window)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 60)
            return json.loads(out)
        except (asyncio.TimeoutError, ValueError) as exc:
            if proc.returncode is None:
                proc.kill()
            raise Lost("the providers could not be asked. `daex doctor` on the machine says why.") from exc

    async def do_devices(self, device: str = "", do: str = "") -> str:
        found = await self._portal("/v1/devices")
        paired, asking = {d["name"]: d for d in found["devices"]}, {d["node"]: d for d in found["pending"]}
        if device and do:
            if device in asking:
                kind, data = events.DEVICE_DECISION, {"node": device, "decision": "deny" if do in ("remove", "read") else "allow", "approve": do == "approve"}
            elif device in paired:
                kind, data = events.DEVICE_SET, {"name": device, **({"remove": True} if do == "remove" else {
                    "may": {"allow": ["read", "chat"], "approve": ["read", "chat", "approve"], "read": ["read"]}.get(do, ["read"])})}
            else:
                return f"There is no device called {plain(device, 60)}."
            got = await self.chat.tell(kind, data, error_or(), 1)
            if got:
                return said(got, "")
            found = await self._portal("/v1/devices")
        lines = [f"**{plain(d['node'], 60)}** asks to connect, from {d['address']}" for d in found["pending"]]
        lines += [f"**{plain(d['name'], 60)}** may {', '.join(d['may'])}{' · connected' if d['connected'] else ''}" for d in found["devices"]]
        return "\n".join(lines or ["No device is paired, and none asks to connect."]) + ("\n-# `/devices device:… do:…` changes one." if lines else "")

    async def do_usage(self) -> str:
        await self.chat.ready()
        u = await self._portal(f"/v1/usage?session={self.chat.session}")

        def tokens(t: dict | None) -> str:
            return f"{t['input']:,} in ({t['cached']:,} of it cached) · {t['output']:,} out" if t and (t["input"] or t["output"]) else "nothing yet"

        return "\n".join([f"This chat: {tokens(u['chat'])}", *(f"-# {a['name']}: {a['used'] or 'nothing yet'}" for a in u["agents"]),
                          *([f"Its agents' budget: {u['budget']}"] if u["budget"] else []), f"Today, every session: {tokens(u['today'])}", f"Last 7 days: {tokens(u['week'])}"])


def ago(when: "str | float") -> str:
    """How long since a time: seconds since 1970, or as the protocol writes it."""
    at = when if isinstance(when, (int, float)) else datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    seconds = max(0, int(datetime.now(timezone.utc).timestamp() - at))
    return next(f"{seconds // size} {unit}{'' if seconds // size == 1 else 's'} ago" for size, unit in ((86_400, "day"), (3_600, "hour"), (60, "minute"), (1, "second"))
                if seconds >= size or size == 1)
