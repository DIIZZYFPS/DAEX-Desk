"""Execution gating: what the agent may change or run, and who said it could.

ADR-0001 section 4: every execution passes an approval gate; the default policy is strict, and
auto-approval allowlists grow deliberately and stay auditable. ADR-0003 section 6: a request is
stored and replayed, any authorised client may answer it, the first answer wins, and an expired
request counts as a denial. This module is the policy and the wording; agent_stdio.py asks and
waits, the Portal stores, replays and records who answered.

Risk tiers
    read       never gated (the read-only tools)
    write      changes a file inside the project folder
    execute    runs a command (which can reach outside the folder)
    sensitive  a write to a secret-looking or repository-internal path, or a command that deletes,
               escalates, publishes or pipes the network into a shell: always asked, whatever
               the allowlist says (the idea of Icarus's capability_registry)

Modes, switched at any moment, one per session (mode.set)
    read   reading goes ahead; every change and command is refused, without asking
    ask    reading goes ahead; every change and command asks (the default)
    auto   changes in the project, commands that look harmless and reading public web pages go
           ahead; what `assess` finds risky asks. It reads the command's text, so it is a seat belt, not a sandbox: a script
           the project holds can do anything once it runs. Where the agent has a sandbox (sandbox.py)
           what goes ahead runs in it, so scripts may go ahead too.
Deny rules and a "deny" default hold in every mode, and the hands given in setup are the limit:
no mode gives the agent a tool it was not given.

Kinds: an answer may also cover every request of the same kind (KINDS), for one agent or for all the
agents of a chat, until the mode is switched to read or ask. The Portal keeps those (`grants`). What
deletes, installs, publishes, touches secrets or acts on another machine has no kind: it always asks.

The policy file (approvals.json, beside the Portal's config) is plain JSON, so it can be read
and edited by hand:

    {"default": "ask", "expire_after": 1800,
     "allow": [{"tool": "run_command", "match": "git status", "root": "/home/me/proj",
                "added_by": "local", "added": "2026-12-17T10:00:00Z"}],
     "deny":  [{"tool": "run_command", "match": "rm -rf *"}]}

`match` is a shell-style pattern (fnmatch) against the command, or the path relative to the
project folder. Rules added by "always" from a client match exactly what was approved.
"""

import difflib
import fnmatch
import json
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import projects

EXPIRE_AFTER = 30 * 60  # seconds; ADR-0004's example policy
DETAIL_CHARS = 4_000  # of a diff or a file shown in a request

# Paths a write never gets through without asking (patterns against the relative path).
SENSITIVE_PATHS = [
    ".env", ".env.*", "*/.env", "*/.env.*", "*.pem", "*.key", "*id_rsa*", "*id_ed25519*",
    ".git/*", "*/.git/*", ".ssh/*", "*/.ssh/*", "*secret*", "*credential*", "*token*",
    ".claude/*", "*.service",
]
# Commands a rule never approves without asking.
DANGEROUS = re.compile(
    r"(\brm\s+-[a-z]*[rf]|\bsudo\b|\bsu\b|\bdd\b|\bmkfs|\bchmod\s+-R|\bchown\b|"
    r"\bgit\s+(push|reset\s+--hard|clean|filter-branch)|\b(curl|wget)\b[^|]*\|\s*(ba|z)?sh|"
    r"\b(irm|iwr|Invoke-RestMethod|Invoke-WebRequest)\b[^|]*\|\s*(iex|Invoke-Expression)\b|"
    r"\b(del|erase)\s+(/[sqf]\s+)*|\b(rd|rmdir)\s+/[sq]|\bRemove-Item\b.*-(Recurse|Force)\b|"
    r"\bformat\s+[a-z]:|\breg\s+(delete|add)\b|\btaskkill\b|\bStop-Process\b|"
    r">\s*/dev/(?!null\b)|\bshutdown\b|\breboot\b|\bsystemctl\b|\bkill(all)?\b|:\(\)\s*\{)",
    re.I,
)

MODES = ("read", "ask", "auto")

# What an answer can cover from then on, and how a person is told of it.
KINDS = {
    "edits": "changes to project files",
    "commands": "commands that look harmless",
    "web": "reading public web pages",
    "scripts": "scripts written inside a command (nothing checks what they do)",
    "network": "commands that use the internet",
    "local": "addresses on this machine or its network",
    "outside": "commands that may reach outside the project",
    "agents": "starting agents",
}
# In auto mode, commands that ask although they are not DANGEROUS: the kind ("": none, so it always
# asks), and why.
_START = r"(?:^|[\s;&|({\\'\"/])"  # a word that starts a command or follows one
RISKY = [(re.compile(pattern, re.I), kind, why) for pattern, kind, why in [
    (_START + r"(rm|rmdir|unlink|shred|truncate|del|erase|rd|Remove-Item|ri|Clear-Content)\b|\s-delete\b|"
     r"\bgit\b.*\b(rm|restore|checkout|switch|stash|rebase|reset|branch\s+-[dD]|config)\b",
     "", "it deletes or discards something"),
    (_START + r"(ssh|scp|sftp|rsync|nc|ncat|telnet|ftp|gh|docker|podman|kubectl)\b",
     "", "it can act on another machine or service"),
    (_START + r"(curl|wget|irm|iwr|Invoke-WebRequest|Invoke-RestMethod)\b|\bgit\b.*\b(fetch|pull|clone|remote)\b",
     "network", "it reaches beyond this machine"),
    (_START + r"(pip3?|pipx|uv|npm|npx|pnpm|yarn|bun|bunx|cargo|gem|go|apt|apt-get|pacman|yay|paru|dnf|brew|winget|choco|scoop)\b"
     r".*\s(install|i|add|get|remove|uninstall|publish|dlx|-[SRU]\w*)\b|" + _START + r"(npx|bunx)\b|"
     r"\bmake\b.*\binstall\b",
     "", "it installs or removes software"),
    (_START + r"(eval|exec|source|xargs|env|printenv|(ba|z|fi|da|k)?sh|Invoke-Expression|iex)\b|\$\(|`|[<>]\(|\s-exec(dir)?\b|"
     r"\b(powershell|pwsh)\b.*\s-(c|command|e|enc|encodedcommand)\b|\bcmd(\.exe)?\s+/c\b|"
     r"\b(python|perl|ruby|node|bun|deno|php)[\d.]*\s+(-\S+\s+)*-{1,2}(c|e|r|p|eval|print)\b|<<",
     "scripts", "it runs something that cannot be checked"),
    (_START + r"(crontab|at|nohup|setsid|disown|systemd-run|Start-Process|schtasks)\b", "", "it leaves something running"),
]]
# `curl ADDRESS | head` only reads a page, if curl is given nothing else and these are all that follows.
CURL_FLAG = re.compile(r"-[sSLfI]+|--(silent|show-error|location|fail|head|compressed)")
READERS = {"head", "tail", "grep", "wc", "cat", "cut", "tr", "jq", "echo"}
VARIABLE = "it may reach outside the project, by a variable"
MOST_ADDRESS = 300  # characters: a longer web address could be carrying something out
# What an agent's request to open a page or to search may hold, for it to be told that it is no more.
PAGE_KEYS = {"url", "prompt", "format", "timeout", "offset"}
SEARCH_KEYS = {"query", "allowed_domains", "blocked_domains"}


@dataclass
class Request:
    tool: str
    subject: str  # what a rule matches: the command, or the relative path
    summary: str  # one line a person can approve from
    detail: str  # the diff, the new file, or the command in full
    risk: str  # write, execute or sensitive
    found: dict = field(default_factory=dict, repr=False, compare=False)  # reasons(), per folder
    outside: bool = False  # a command that is to run outside the agent's sandbox


def diff(path: str, old: str, new: str) -> str:
    lines = difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                 f"a/{path}", f"b/{path}", n=2)
    text = "".join(line if line.endswith("\n") else line + "\n" for line in lines)  # a file may end without one
    return text if len(text) <= DETAIL_CHARS else text[:DETAIL_CHARS] + "\n… (diff cut here)"


def sensitive_path(path: str) -> bool:
    return any(fnmatch.fnmatch(path.lower(), p) for p in SENSITIVE_PATHS)


def describe(tool: str, args: dict, root: Path) -> Request:
    """What a gated call would do, in words a person can approve from."""
    if tool == "run_command":
        command = str(args.get("command", "")).strip()
        risk = "sensitive" if DANGEROUS.search(command) else "execute"
        outside = bool(args.get("outside"))
        return Request(tool, command, f"run `{_one_line(command, 120)}` in {root.name}" + (", outside its sandbox" if outside else ""),
                       f"$ {command}\n(in {root})", risk, outside=outside)
    if tool == "delegate":  # a rule allows an agent, whatever the task
        agent, task = str(args.get("agent", "")), str(args.get("task", ""))
        return Request(tool, agent, f"hand a task to {agent}: {_one_line(task, 100)}",
                       f"{task[:DETAIL_CHARS]}\n(in its own copy of the project)", "execute")
    if tool == "assign_lead":
        lead, task = str(args.get("lead", "")), str(args.get("task", ""))
        return Request(tool, lead, f"give a feature to the lead {lead}: {_one_line(task, 100)}",
                       f"{task[:DETAIL_CHARS]}\n(it hands out the parts to agents, each in its own copy of the project)", "execute")
    if tool == "land_worker":  # work nobody has looked at yet: always asked
        worker = str(args.get("worker", ""))
        return Request(tool, worker, f"bring {worker}'s work into {root.name if root else 'the project'}", "", "sensitive")

    if tool == "open_project":  # a folder the user has not listed: theirs to decide, each time
        folder = str(args.get("folder", ""))
        home = projects.is_home(folder)
        return Request(tool, folder, f"open {'your whole home folder' if home else 'the folder'} {_one_line(folder, 120)}",
                       f"{folder}\n" + ("Do you trust him and the agents with it? They could read everything in it, but not where keys and "
                                        "sign-ins are usually kept.\n" if home else "") + "(it becomes one of your projects: he and the agents can read it, and change it as the mode allows)", "sensitive")

    path = str(args.get("path", "")).strip()
    target = (root / path).resolve()
    try:
        rel = str(target.relative_to(root.resolve()))
    except ValueError:
        rel = path  # the tool refuses it anyway; the request still says what was asked
    old = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else None
    if tool == "write_file":
        new = str(args.get("content", ""))
        if old is None:
            summary = f"create {rel} ({len(new):,} chars)"
            detail = new if len(new) <= DETAIL_CHARS else new[:DETAIL_CHARS] + "\n… (cut here)"
        else:
            summary = f"overwrite {rel} ({len(old):,} → {len(new):,} chars)"
            detail = diff(rel, old, new)
    else:  # edit_file
        before, after = str(args.get("old", "")), str(args.get("new", ""))
        summary = f"edit {rel}"
        detail = (diff(rel, old, old.replace(before, after, 1))
                  if old is not None and before and old.count(before) == 1
                  else f"replace\n{before}\nwith\n{after}")
    return Request(tool, rel, summary, detail, "sensitive" if sensitive_path(rel) else "write")


def _unwrapped(command: str) -> str:
    """The command in `bash -lc "command"`, as some agents send each one: rules and auto mode go by
    what is run, not by the shell that runs it. Anything but exactly that shape is left as it is."""
    try:
        words = shlex.split(command)
    except ValueError:
        return command
    if len(words) == 3 and re.fullmatch(r"(?:/(?:usr/)?bin/)?(?:ba|z|da)?sh", words[0]) and words[1] in ("-c", "-lc"):
        return words[2]
    return command


def describe_agent(call: dict, root: Path) -> Request | None:
    """What another agent (agents.py) asks leave for: an ACP tool call, made in its folder `root`.
    None when it only reads there. What cannot be told from the call is sensitive: it always asks."""
    kind, title = str(call.get("kind") or "other"), _one_line(str(call.get("title") or "use a tool"), 120)
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    parts = [c for c in call.get("content") or [] if isinstance(c, dict)]
    if kind == "execute":
        command = next((raw[k] for k in ("command", "CommandLine", "cmd") if raw.get(k)), None)
        if isinstance(command, list):
            command = shlex.join(str(c) for c in command)
        if isinstance(command, str):
            return describe("run_command", {"command": _unwrapped(command)}, root)
    diffs = [c for c in parts if c.get("type") == "diff" and c.get("path")]
    paths = [str(p["path"]) for p in [*(call.get("locations") or []), *diffs] if isinstance(p, dict) and p.get("path")]
    rels, inside = [], bool(paths)
    for path in dict.fromkeys(paths):
        target = (root / path).resolve()
        if target.is_relative_to(root.resolve()):
            rels.append(str(target.relative_to(root.resolve())))
        else:
            rels.append(path)
            inside = False
    plain = inside and not any(sensitive_path(r) for r in rels)
    if kind in ("read", "search") and plain:
        return None
    if kind in ("edit", "delete", "move") and paths:
        detail = "\n".join(diff(rels[0] if len(rels) == 1 else str(d["path"]), str(d.get("oldText") or ""),
                                 str(d.get("newText") or "")) for d in diffs)[:DETAIL_CHARS]
        return Request("edit_file", ", ".join(rels), f"{kind} {_one_line(', '.join(rels), 120)}",
                       detail or title, "write" if plain else "sensitive")
    if kind == "fetch" and raw:
        keys = {str(k).lower(): v for k, v in raw.items()}
        if set(keys) <= PAGE_KEYS and isinstance(keys.get("url"), str):
            return Request("web_read", keys["url"], f"read {_one_line(keys['url'], MOST_ADDRESS)}",
                           f"{keys['url']}\n{keys.get('prompt') or ''}".strip()[:DETAIL_CHARS], "execute")
        if set(keys) <= SEARCH_KEYS and isinstance(keys.get("query"), str):
            return Request("web_search", keys["query"], f"search the web for {_one_line(keys['query'], 120)}", keys["query"][:DETAIL_CHARS], "execute")
    said = "\n".join(str((c.get("content") or {}).get("text") or "") for c in parts if c.get("type") == "content")
    detail = said.strip() or json.dumps(raw, indent=1)
    return Request("agent_tool", title, title, detail[:DETAIL_CHARS], "sensitive")


def _address(url: str) -> tuple[str, str] | None:
    """Why opening this web address is more than reading a public page: the kind, and the words."""
    import web  # here: it needs the harness, which a policy does not

    try:
        parts = urlsplit(url)
        if parts.username or parts.password:
            return "", "its address holds a name or a password"
        if re.search(r"(token|secret|key|password|passwd|auth)[^=&]*=", parts.query, re.I):
            return "", "its address may hold a secret"
        if len(url) > MOST_ADDRESS:
            return "", "its address is long enough to carry something out"
        web.public(url)
    except (web.WebError, ValueError) as exc:
        return "local", str(exc).rstrip(".")
    return None


def _web_reads(command: str) -> tuple[list[str], str] | None:
    """The addresses a command reads with curl, and the rest of it, if reading is all curl does in it."""
    if "curl" not in command or any(c in command for c in "$`\\\n"):
        return None
    lexer = shlex.shlex(re.sub(r"\s2>\s*(&1|/dev/null)(?=\s|$|[|;&])", " ", command), posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        parts: list[list[str]] = [[]]
        for word in lexer:
            if word in ("|", "||", "&&", ";"):
                parts.append([])
            elif set(word) <= set("();<>|&"):
                return None
            else:
                parts[-1].append(word)
    except ValueError:
        return None
    urls, rest = [], []
    for words in filter(None, parts):
        if words[0] != "curl":
            if words[0] not in READERS:
                return None
            rest.append(shlex.join(words))
            continue
        left, here = words[1:], []
        while left:
            word = left.pop(0)
            if word in ("-m", "--max-time") and left and left[0].isdigit():
                left.pop(0)
            elif re.match(r"https?://", word, re.I):
                here.append(word)
            elif not CURL_FLAG.fullmatch(word):
                return None
        if not here:
            return None
        urls += here
    return urls, "; ".join(rest)


def reasons(request: Request, root: str) -> list[tuple[str, str]]:
    """Everything auto mode asks about in this: each a kind (KINDS; "" for what always asks) and why."""
    if root not in request.found:
        request.found[root] = list(_reasons(request, root))
    return request.found[root]


def _reasons(request: Request, root: str):
    if request.risk == "sensitive":
        yield "", "it is sensitive"
        return
    if request.tool in ("delegate", "assign_lead"):
        return
    if request.tool == "web_search":
        if len(request.subject) > MOST_ADDRESS:
            yield "", "it is long enough to carry something out"
        return
    if request.tool == "web_read":
        if found := _address(request.subject):
            yield found
        return
    if request.tool != "run_command":
        if request.risk != "write":
            yield "", "it is not a change to a project file"
        return
    command = request.subject
    if read := _web_reads(command):
        urls, command = read
        yield from filter(None, map(_address, urls))
    if request.outside:
        yield "outside", "it is to run outside the sandbox"
    for pattern, kind, why in RISKY:
        if pattern.search(command):
            yield kind, why
    base = Path(root).resolve()
    secret = any(sensitive_path(w) for w in re.split(r"[\s=:;|&<>()'\",]+", command))
    outside = variable = False
    for word in re.split(r"[\s=:;|&<>()'\",]+", re.sub(r"https?://[^\s'\"]+", "", command)):
        if sensitive_path(word) or word.rstrip("/").endswith(".git"):
            secret = True
        elif word in ("", "/dev/null"):
            continue
        elif "$" in word:
            variable = True
        elif word.startswith("~") or (
                (word.startswith("/") or ".." in word.split("/"))
                and not (base / word).resolve().is_relative_to(base)):
            outside = True
    if secret:
        yield "", "it touches something that may be secret"
    if outside:
        yield "outside", "it may reach outside the project"
    elif variable:  # in a sandbox, where it leads matters less
        yield "outside", VARIABLE


def assess(request: Request, root: str, boxed: bool = False) -> str:
    """Why auto mode asks before this, or "" when it goes ahead. `boxed`: it would run in a sandbox,
    which answers for what a script in it does."""
    return next((why for kind, why in reasons(request, root)
                 if not (boxed and request.tool == "run_command" and (kind == "scripts" or why == VARIABLE))), "")


def kinds(request: Request, root: str) -> list[str]:
    """The kinds an answer must cover for requests like this one to go ahead; none if they always ask."""
    plain = {"delegate": "agents", "assign_lead": "agents", "run_command": "commands", "web_read": "web", "web_search": "web"}
    if request.tool == "run_command" and _web_reads(request.subject):
        plain["run_command"] = "web"
    found = [kind for kind, _ in reasons(request, root)] or [plain.get(request.tool, "edits")]
    return list(dict.fromkeys(found)) if all(found) else []


def offer(request: Request, root: str) -> dict:
    """What a request says of its kind, so that a client can offer to allow all of it."""
    found = kinds(request, root)
    return {"kinds": {"ids": found, "label": " and ".join(KINDS[k] for k in found)}} if found else {}


def granted(answer: dict, request: Request, root: str) -> dict:
    """What an approval covers beyond this one request: {"granted": {scope, ids, label}}, or nothing."""
    found = offer(request, root).get("kinds")
    if answer.get("decision") != "approve" or answer.get("scope") not in ("agent", "team") or not found:
        return {}
    return {"granted": {"scope": answer["scope"], **found}}


def _one_line(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _matches(rule: dict, request: Request, root: str) -> bool:
    if rule.get("tool") not in (request.tool, "*"):
        return False
    if rule.get("root") not in (None, "*", root):
        return False
    pattern = str(rule.get("match", "*"))
    subject = request.subject
    if request.tool == "run_command":
        try:  # "git  status" and "git status" are the same command
            subject = " ".join(shlex.split(subject))
        except ValueError:
            pass
    return fnmatch.fnmatchcase(subject, pattern)


class Policy:
    """The user's approvals policy: strict unless they said otherwise."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.default = "ask"
        self.expire_after = EXPIRE_AFTER
        self.allow: list[dict] = []
        self.deny: list[dict] = []
        self.load()

    def load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # a broken file leaves the strict default
        self.default = "deny" if saved.get("default") == "deny" else "ask"
        self.expire_after = max(1, int(saved.get("expire_after") or EXPIRE_AFTER))
        self.allow = [r for r in saved.get("allow", []) if isinstance(r, dict)]
        self.deny = [r for r in saved.get("deny", []) if isinstance(r, dict)]

    def decide(self, request: Request, root: str, mode: str = "ask",
               project: str | None = None, grants=(), boxed: bool = False) -> tuple[str, dict | None]:
        """("deny" | "allow" | "ask", what decided: the rule, {"mode": mode}, {"kinds": [...]}, or None).
        `grants`: the kinds the user allowed this agent until the mode is switched. `boxed`: what
        goes ahead by the mode or a kind runs in a sandbox.
        `root` is where it happens; `project` the folder rules name, when that is another
        (an agent works in a copy of the project: worktree.py)."""
        self.load()  # edited by hand, or by another session's "always"
        for rule in self.deny:
            if _matches(rule, request, project or root):
                return "deny", rule
        if mode == "read" and request.tool != "open_project":  # that is for reading too
            return "deny", {"mode": mode}
        if request.risk != "sensitive":
            for rule in self.allow:
                if _matches(rule, request, project or root):
                    return "allow", rule
        if self.default == "deny":
            return "deny", None
        if mode == "auto" and not assess(request, root, boxed):
            return "allow", {"mode": mode}
        if grants and (found := kinds(request, root)) and set(found) <= set(grants):
            return "allow", {"kinds": found}
        return "ask", None

    def remember(self, request: Request, root: str, by: str) -> dict | None:
        """Allow exactly this from now on ("always"). Sensitive requests are never remembered."""
        if request.risk == "sensitive" or not self.path:
            return None
        subject = request.subject
        if request.tool == "run_command":
            try:
                subject = " ".join(shlex.split(subject))
            except ValueError:
                pass
        rule = {"tool": request.tool, "match": _escape(subject), "root": root, "added_by": by,
                "added": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        self.load()
        self.allow.append(rule)
        data = {"default": self.default, "expire_after": self.expire_after,
                "allow": self.allow, "deny": self.deny}
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.path)
        return rule


def _escape(text: str) -> str:
    """A pattern that matches only `text` (fnmatch's special characters bracketed)."""
    return re.sub(r"([*?\[])", r"[\1]", text)
