"""Run another coding agent as a DAEX session: the event protocol on one side, ACP on the other.

    python acp_worker.py --agent NAME --cwd COPY --project FOLDER --branch BRANCH --session ID
                         --conversation ID --state FILE [--mode read|ask|auto] [--approvals FILE]
                         [--turns-from N]

The Portal starts this in place of agent_stdio.py for a session whose agent is not Icarus, and
it speaks the same events (schema/v1/events.json), so clients follow, steer, approve and stop
it as they do Icarus. The agent (agents.py) is a subprocess speaking the Agent Client
Protocol v1: JSON-RPC 2.0, one message per line, on its stdin and stdout.

    message.user            session/prompt, one at a time; the reply's last words are message.final
    session/update          status: steps, what it says on the way, how full its context is
    session/request_permission   gate.py decides; what it leaves open is an approval.request
    turn.control stop       session/cancel
    mode.set                gate.py's mode, and the agent's own where one fits
    team_mcp.py's tools     portal.request, which the Portal answers (--talk)

The agent uses its own tools, under its own settings: gate.py only sees what it asks leave for.
It starts in a copy of the project (worktree.py), but nothing here confines it to that, unless the
config names the folders it keeps things in (agents.NAME.writes): then it runs in a sandbox
(sandbox.py). When it acts without asking, that is said.

The agent's session id is kept in --state, so a worker started again goes on where it was.
"""

import argparse
import asyncio
import json
import os
import re
import secrets
import signal
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import agents
import events
import daexconfig
import gate
import sandbox
import team_mcp
import worktree

STOP_GRACE = 15.0  # how long a stopped agent has to end its turn
LINE = 64 * 2**20  # the longest message read, in bytes: a tool call can carry whole files
ACTS = ("edit", "delete", "move", "execute")

BRIEF = """You are working on your own copy of the project {project}, kept in git on the branch {branch}. \
Work only inside this folder. Do not push, switch branches or change the project's other checkouts; your \
changes are committed for you after each reply. When you are done, finish with a short plain-text summary: \
what you found or changed, how you checked it, and anything the user should know.

The task:
{task}"""


TALK = """

(Other agents may be at work on the same project, each in its own copy. If your task depends on what one of \
them does, the tools team and team_send of the MCP server daex-team show who they are and ask; otherwise \
leave them be.)"""


BOXED = """

(You run in a sandbox: only this folder and /tmp can be written. .git cannot, so leave committing to DAEX.)"""


class AgentGone(RuntimeError):
    """The agent's process ended, or stopped answering."""


class RpcError(RuntimeError):
    """The agent's answer was an error."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.signed_out = code == -32000  # ACP's "authentication required"


def explain(exc: Exception, spec: agents.AgentSpec) -> str:
    """What went wrong, and for a sign-in what to do: only the user can sign in to an agent."""
    if getattr(exc, "signed_out", False):
        return f"it is not signed in, or its sign-in has ended. To sign in: {spec.how_to_sign_in()}"
    return str(exc)


class Acp:
    """The client's end of an ACP connection to a subprocess."""

    def __init__(self, on_update, on_permission):
        self.on_update, self.on_permission = on_update, on_permission
        self.proc: asyncio.subprocess.Process | None = None
        self.errors: list[str] = []  # the last lines it wrote to stderr
        self._calls: dict[int, asyncio.Future] = {}
        self._next = 0
        self._tasks: set[asyncio.Task] = set()
        self.gone = asyncio.Event()

    async def start(self, command: list[str], cwd: Path, env: dict) -> None:
        import subprocess
        program = shutil.which(command[0], path=env.get("PATH")) or command[0]  # a .cmd on Windows needs its full name
        opts = ({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True})
        self.proc = await asyncio.create_subprocess_exec(
            program, *command[1:], cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=LINE, **opts)
        self._keep(self._read())
        self._keep(self._drain())

    def _keep(self, work) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drain(self) -> None:
        async for line in self.proc.stderr:
            self.errors = [*self.errors, line.decode(errors="replace").rstrip()][-8:]

    async def _read(self) -> None:
        try:
            async for line in self.proc.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue  # something it printed
                if isinstance(message, dict):
                    self._take(message)
        except ValueError:
            self.errors.append("it sent a message too long to read")
        self.gone.set()
        for future in self._calls.values():
            if not future.done():
                future.set_exception(AgentGone(self.why()))
        self._calls.clear()

    def why(self) -> str:
        said = next((e for e in reversed(self.errors) if e.strip()), "")
        return "the agent's process ended" + (f": {said[:300]}" if said else "")

    def _take(self, m: dict) -> None:
        if "method" in m:
            params = m.get("params") if isinstance(m.get("params"), dict) else {}
            if "id" in m:
                self._keep(self._answer(m["id"], m["method"], params))
            elif m["method"] == "session/update" and isinstance(params.get("update"), dict):
                self.on_update(params["update"])
            return
        future = self._calls.pop(m.get("id"), None)
        if future is None or future.done():
            return
        if "error" in m:
            error = m["error"] if isinstance(m["error"], dict) else {}
            data = error.get("data")
            more = data if isinstance(data, str) else data.get("details") or data.get("message") if isinstance(data, dict) else ""
            future.set_exception(RpcError(": ".join(str(x) for x in (error.get("message"), more) if x) or "it failed",
                                          error.get("code")))
        else:
            future.set_result(m.get("result") if isinstance(m.get("result"), dict) else {})

    async def _answer(self, id_, method: str, params: dict) -> None:
        if method != "session/request_permission":  # no files or terminals are offered: it has its own
            return self._send({"id": id_, "error": {"code": -32601, "message": f"{method} is not offered"}})
        try:
            outcome = await self.on_permission(params)
        except Exception as exc:  # no answer would leave it waiting for good
            print(f"a permission request failed: {exc!r}", file=sys.stderr)
            outcome = None
        self._send({"id": id_, "result": {"outcome": {"outcome": "selected", "optionId": outcome} if outcome
                                          else {"outcome": "cancelled"}}})

    def _send(self, message: dict) -> None:
        if not self.gone.is_set() and not self.proc.stdin.is_closing():
            self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())

    def notify(self, method: str, **params) -> None:
        self._send({"method": method, "params": params})

    async def call(self, method: str, **params) -> dict:
        if self.gone.is_set():
            raise AgentGone(self.why())
        self._next += 1
        future = self._calls[self._next] = asyncio.get_running_loop().create_future()
        self._send({"id": self._next, "method": method, "params": params})
        return await future

    async def close(self) -> None:
        """End it and what it started: it leads a process group of its own, where there are such."""
        if self.proc is None:
            return
        if sys.platform == "win32":
            import subprocess
            try:
                proc = await asyncio.create_subprocess_exec(
                    "taskkill", "/T", "/F", "/PID", str(self.proc.pid),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW)
                await asyncio.wait_for(proc.wait(), 5.0)
            except (OSError, asyncio.TimeoutError):
                try:
                    self.proc.kill()
                except ProcessLookupError:
                    pass
            try:
                await asyncio.wait_for(self.proc.wait(), 2.0)
            except asyncio.TimeoutError:
                pass
            return
        for hard, wait in ((False, 2.0), (True, 1.0)):
            try:
                if hasattr(os, "killpg"):
                    os.killpg(self.proc.pid, signal.SIGKILL if hard else signal.SIGTERM)
                else:
                    self.proc.kill() if hard else self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), wait)
            except (ProcessLookupError, PermissionError, asyncio.TimeoutError):
                pass


def phrase(call: dict, root: Path) -> str:
    """The work line for a step, worded from its kind as Icarus's are."""
    kind, title = call.get("kind"), " ".join(str(call.get("title") or call.get("name") or "working").split())[:100]
    paths = [p.get("path") for p in call.get("locations") or [] if isinstance(p, dict) and p.get("path")]
    where = ""
    if paths:
        try:
            where = Path(paths[0]).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            where = str(paths[0]).removeprefix(f"{root}{os.sep}").removeprefix(f"{root}/")
    doing = {"read": "reading", "edit": "editing", "delete": "deleting", "move": "moving"}.get(kind)
    if doing and where:
        return f"{doing} {where}" + (f" and {len(paths) - 1} more" if len(paths) > 1 else "")
    return f"running `{title}`" if kind == "execute" else title


def plain(text: str) -> str:
    """Links to files are to the agent's own copy: their words are enough."""
    return re.sub(r"\[([^\]\n]+)\]\(file://[^)\n]*\)", r"\1", text).strip()


def output(call: dict, root: Path) -> str:
    out = []
    for c in call.get("content") or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "diff":
            out.append(gate.diff(str(c.get("path") or "").removeprefix(f"{root}/"), str(c.get("oldText") or ""), str(c.get("newText") or "")))
        elif c.get("type") == "content" and isinstance(c.get("content"), dict):
            out.append(str(c["content"].get("text") or ""))
    return "\n".join(out).strip() or str(call.get("printed") or "").strip()


async def greet(acp: Acp) -> dict:
    hello = await acp.call("initialize", protocolVersion=1, clientInfo={"name": "daex", "title": "DAEX", "version": "1"},
                           clientCapabilities={"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False})
    if hello.get("protocolVersion") != 1:
        raise RpcError(f"it speaks version {hello.get('protocolVersion')} of the protocol, and DAEX version 1")
    return hello


def model_of(opened: dict) -> tuple[str, dict | None]:
    """The model a session opened with, and the option that sets it, where there is one."""
    option = next((o for o in opened.get("configOptions") or [] if isinstance(o, dict) and "model" in (o.get("category"), o.get("id"))), None)
    return str((option or {}).get("currentValue") or (opened.get("models") or {}).get("currentModelId") or ""), option


async def check(spec: agents.AgentSpec, timeout: float = 60.0) -> tuple[bool, str]:
    """Whether it starts and is signed in, by opening a session with it. Nothing is asked of its
    model, so it costs nothing; what an agent says of its own sign-in can be out of date."""
    async def nobody(_params):
        return None
    acp = Acp(lambda update: None, nobody)

    async def opens(folder: str) -> str:
        await acp.start(spec.command, Path(folder), await asyncio.to_thread(spec.environment))
        await greet(acp)
        return model_of(await acp.call("session/new", cwd=folder, mcpServers=[]))[0]
    with tempfile.TemporaryDirectory(prefix="daex-", ignore_cleanup_errors=True) as folder:
        try:
            model = await asyncio.wait_for(opens(folder), timeout)
            return True, "starts and is signed in" + (f", on {model}" if model else "")
        except asyncio.TimeoutError:
            return False, f"it did not open a session in {timeout:.0f} seconds"
        except (RpcError, AgentGone, OSError) as exc:
            return False, explain(exc, spec)
        finally:
            await acp.close()


def team_call(call: dict) -> bool:
    """Whether what it asks leave for is one of the team tools, which need none: the Portal limits
    them. A title is the agent's word, so nothing that also runs, opens or changes something passes."""
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    raw = raw.get("arguments") if isinstance(raw.get("arguments"), dict) else raw  # some wrap them, naming server and tool
    title = str(call.get("title") or "")
    return (call.get("kind") in (None, "other", "think") and "daex-team" in title.replace("_", "-")
            and bool(re.search(r"team(_send)?\W*$", title)) and set(raw) <= {"to", "kind", "text"}
            and not call.get("locations") and not any(c.get("type") == "diff" for c in call.get("content") or [] if isinstance(c, dict)))


class Door:
    """Where this agent's team_mcp.py knocks: a port on this machine only, opened by a key that
    only that program was given. All it can do is speak on the team as this agent."""

    def __init__(self, request):
        self.request, self.key, self.server = request, secrets.token_hex(16), None

    async def open(self) -> list[dict]:
        """The servers to name to the agent."""
        self.server = await asyncio.start_server(self._take, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        return [{"name": team_mcp.NAME, "command": sys.executable, "args": [str(Path(team_mcp.__file__).resolve())],
                 "env": [{"name": "DAEX_TEAM_PORT", "value": str(port)}, {"name": "DAEX_TEAM_KEY", "value": self.key}]}]

    async def _take(self, reader, writer) -> None:
        try:
            m = json.loads(await asyncio.wait_for(reader.readline(), 10))
            if isinstance(m, dict) and secrets.compare_digest(str(m.get("key")), self.key):
                args = m.get("args") if isinstance(m.get("args"), dict) else {}
                action = {"team": "team", "team_send": "send"}[m.get("tool")]
                text = await self.request(action, **{k: args[k] for k in ("to", "kind", "text") if k in args})
                writer.write((json.dumps({"text": text}) + "\n").encode())
                await writer.drain()
        except (ValueError, KeyError, TypeError, OSError, asyncio.TimeoutError):
            pass  # it is told that the connection closed
        finally:
            writer.close()


class Worker:
    def __init__(self, args: argparse.Namespace, spec: agents.AgentSpec):
        self.args, self.spec = args, spec
        self.stream = events.Stream(args.session, args.conversation)
        self.actor = {"kind": "worker", "name": spec.title}
        self.policy = gate.Policy(args.approvals)
        self.mode = args.mode
        self.grants = {k for k in args.grants.split(",") if k in gate.KINDS}
        self.acp = Acp(self.update, self.permission)
        self.id = ""  # the agent's own session
        self.started = False  # the agent has had its first task, and the brief with it
        self.restored = False
        self.quiet = False  # what it sends now is the past, being replayed
        self.modes: list[str] = []
        self.first_mode = ""
        self.mode_trouble = ""  # its mode is not the one DAEX wanted: said at each turn
        self.no_box = ""  # why it is not in the sandbox the config asks for: said once
        self.model = ""
        self.turn: int | None = None
        self.turns = args.turns_from
        self.queue: "asyncio.Queue[dict | None]" = asyncio.Queue()
        self.cancelled: set[int] = set()
        self.stopping = asyncio.Event()
        self.calls: dict[str, dict] = {}  # the turn's tool calls, as far as they are known
        self.shown: set[str] = set()
        self.asked: set[str] = set()  # the calls it asked leave for
        self.unasked_said = False
        self.refused = False  # something it asked for, in this turn
        self.plan = ""  # the plan it offered to carry out, where that was not allowed: its answer
        self.words: list[str] = []  # what it is saying, since its last step
        self.waiting: dict[str, dict] = {}
        self.door = Door(self.portal) if args.talk else None
        self.servers: list[dict] = []  # MCP servers the agent is to start: the team tools
        self.box: sandbox.Box | None = None
        self.cost = 0.0  # of its session so far, as it last said
        self.requests: dict[str, asyncio.Future] = {}  # of the Portal, until it replies

    async def portal(self, action: str, **data) -> str:
        """Ask the Portal for something on the team (portal/team.py)."""
        request_id = events.new_id("r")
        reply = self.requests[request_id] = asyncio.get_running_loop().create_future()
        self.emit(events.PORTAL_REQUEST, id=request_id, action=action, turn=self.turn, **data)
        try:
            return await reply
        finally:
            self.requests.pop(request_id, None)

    # ---- events out ----
    def emit(self, event_type: str, actor: dict | None = None, **data) -> None:
        sys.stdout.write(json.dumps(self.stream.event(event_type, data, actor or self.actor)) + "\n")
        sys.stdout.flush()

    def status(self, kind: str, text: str, **more) -> None:
        self.emit(events.STATUS, turn=self.turn, kind=kind, text=text, **more)

    def error(self, code: str, message: str, turn: int | None = None) -> None:
        self.emit(events.ERROR, events.SYSTEM, turn=turn, code=code, message=message)

    # ---- the agent's session ----
    async def open(self) -> None:
        if self.door:
            try:
                self.servers = await self.door.open()
            except OSError as exc:  # it works alone then
                print(f"no team tools: {exc}", file=sys.stderr)
        command = self.spec.command
        if self.spec.writes is not None:
            mode = str((daexconfig.load().get("workers") or {}).get("sandbox") or "auto")
            try:
                self.box = await asyncio.to_thread(sandbox.find, mode, self.args.cwd, self.args.project, self.spec.writes)
            except RuntimeError as exc:
                raise RpcError(str(exc)) from exc
            if self.box:
                await asyncio.to_thread(worktree.confine, self.box.copy)
                command = [self.spec.which(command[0]) or command[0], *command[1:]]
                self.box.reads = [Path(team_mcp.__file__).resolve().parent, *(Path(c).parent for c in command if os.path.isabs(c) and Path(c).is_file())]
                command = self.box.wrap(command, self.args.cwd, network=True)
            elif mode != "off":
                self.no_box = f"{self.spec.title} is not held to its copy: {sandbox.why_not()}"
        await self.acp.start(command, self.args.cwd, self.spec.environment())
        can = (await greet(self.acp)).get("agentCapabilities") or {}
        saved = self._saved()
        self.cost = float(self._saved("cost") or 0) if saved else 0.0
        if saved:
            how = "session/resume" if "resume" in (can.get("sessionCapabilities") or {}) else "session/load" if can.get("loadSession") else ""
            self.quiet = True
            try:
                if how:
                    opened = await self.acp.call(how, sessionId=saved, cwd=str(self.args.cwd), mcpServers=self.servers)
                    self.id, self.started, self.restored = saved, True, True
                    return await self._settle(opened)
            except RpcError as exc:  # it no longer has it
                print(f"{how} failed: {exc}", file=sys.stderr)
            finally:
                self.quiet = False
        await self.fresh()

    async def fresh(self) -> None:
        try:
            opened = await self.acp.call("session/new", cwd=str(self.args.cwd), mcpServers=self.servers)
        except RpcError as exc:
            if not self.servers or getattr(exc, "signed_out", False):
                raise
            print(f"it would not start with the team tools: {exc}", file=sys.stderr)
            self.servers = []  # it works alone then
            opened = await self.acp.call("session/new", cwd=str(self.args.cwd), mcpServers=[])
        self.id, self.started, self.cost = str(opened.get("sessionId") or ""), False, 0.0
        if not self.id:
            raise RpcError("it did not start a session")
        await self._settle(opened)

    async def _settle(self, opened: dict) -> None:
        """Its modes and model, from what it offers."""
        modes = opened.get("modes") or {}
        self.modes = [str(m.get("id")) for m in modes.get("availableModes") or []]
        self.first_mode = self.first_mode or str(modes.get("currentModeId") or "")
        self.model, option = model_of(opened)
        if self.spec.model and self.spec.model != self.model:
            try:
                if option:
                    await self.acp.call("session/set_config_option", sessionId=self.id, configId=option["id"], value=self.spec.model)
                else:
                    await self.acp.call("session/set_model", sessionId=self.id, modelId=self.spec.model)
            except RpcError as exc:
                raise RpcError(f"it would not use the model {self.spec.model} (config: agents.{self.spec.name}.model): {exc}") from exc
            self.model = self.spec.model
        await self.apply_mode()

    async def apply_mode(self) -> None:
        named = self.spec.modes.get(self.mode)
        wanted, self.mode_trouble = named or self.first_mode, ""
        if wanted in self.modes:
            try:
                await self.acp.call("session/set_mode", sessionId=self.id, modeId=wanted)
            except RpcError as exc:  # what it asks still goes by gate.py's mode
                self.mode_trouble = str(exc)
        elif named and self.modes:
            self.mode_trouble = "it has no such mode"
        if self.mode_trouble:
            self.mode_trouble = f"{self.spec.title} could not be put in its mode {wanted} ({self.mode_trouble}): it may act without asking"

    def _saved(self, what: str = "acp") -> str:
        try:
            return str(json.loads(self.args.state.read_text(encoding="utf-8")).get(what) or "")
        except (OSError, ValueError, AttributeError):
            return ""

    def _save(self) -> None:
        self.args.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.args.state.with_suffix(".tmp")
        tmp.write_text(json.dumps({"agent": self.spec.name, "acp": self.id, "cost": self.cost}), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.args.state)

    # ---- what it does, as it does it ----
    def update(self, u: dict) -> None:
        if self.quiet or self.turn is None:
            return
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self.words.append(str((u.get("content") or {}).get("text") or ""))
        elif kind in ("tool_call", "tool_call_update"):
            call_id = str(u.get("toolCallId"))
            new = call_id not in self.calls
            call = self.calls.setdefault(call_id, {})
            call.update({k: v for k, v in u.items() if v is not None})
            shown = (u.get("_meta") or {}).get("terminal_output_delta") if isinstance(u.get("_meta"), dict) else None
            if isinstance(shown, dict):  # Codex's way to send what a command printed; others use `content`
                call["printed"] = (call.get("printed", "") + str(shown.get("data") or ""))[-20_000:]
            if new:
                self.say_so_far()
                self.status("thinking", phrase(call, self.args.cwd))  # under way: the list of sessions shows it
            if call.get("status") in ("completed", "failed") and call_id not in self.shown:
                self.shown.add(call_id)
                self.step(call_id, call)
        elif kind == "plan":
            entries = [e for e in u.get("entries") or [] if isinstance(e, dict)]
            now = next((e for e in entries if e.get("status") == "in_progress"), None)
            if now:
                done = sum(e.get("status") == "completed" for e in entries)
                self.status("note", f"step {done + 1} of {len(entries)}: {now.get('content')}")
        elif kind == "usage_update" and isinstance(u.get("cost"), dict) and u["cost"].get("currency", "USD") == "USD":
            self.used(cost=u["cost"].get("amount"))
        if kind == "usage_update" and u.get("size"):
            used, size = int(u.get("used") or 0), int(u["size"])
            self.status("context", f"{used} of {size} tokens", context={"tokens": used, "budget": size, "high": 1.0, "trims": 0})

    def used(self, tokens=0, cost=None) -> None:
        """For the chat's budget: what was used since it last said. Cost is told as the session's so far."""
        try:
            new = 0.0 if cost is None else float(cost) - self.cost if float(cost) >= self.cost else float(cost)
            self.cost = self.cost if cost is None else float(cost)
            if tokens or new:
                self.emit(events.WORKER_USAGE, tokens=float(tokens), cost=new)
        except (TypeError, ValueError):
            pass

    def say_so_far(self) -> None:
        """What it said before a step is said on the way; only its last words are the reply."""
        text = plain("".join(self.words))
        self.words = []
        if text:
            self.status("note", text)

    def step(self, call_id: str, call: dict) -> None:
        text, out = phrase(call, self.args.cwd), output(call, self.args.cwd)
        if call.get("status") == "failed":
            text += " (failed)"
        raw = call.get("rawInput")
        # Antigravity calls its use of an MCP tool a command
        ours = bool(self.servers and re.search(r"\bteam(_send)?$", str(call.get("title") or ""))
                    and not (isinstance(raw, dict) and {"command", "CommandLine", "cmd"} & set(raw)))
        if call.get("kind") in ACTS and not ours and call_id not in self.asked and not self.spec.notes(call) and self.mode != "auto" and not self.unasked_said:
            self.unasked_said = True
            self.status("approval", f"{self.spec.title} ran a command without asking: its own rules let some through, whatever the mode here"
                        if call.get("kind") == "execute" else
                        f"{self.spec.title} acts without asking: its own settings allow it, whatever the mode here")
        self.status("tool", text, tool={"name": str(call.get("name") or call.get("kind") or "tool"),
                                        "args": json.dumps(raw)[:2000] if raw else "", "output": out[:2000], "chars": len(out)})

    # ---- what it asks leave for ----
    async def permission(self, params: dict) -> str | None:
        """The option to answer with; None: cancelled."""
        given = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        call_id = str(given.get("toolCallId"))
        call = {**self.calls.get(call_id, {}), **{k: v for k, v in given.items() if v is not None}}
        self.asked.add(call_id)
        options: dict[str, str] = {}
        for o in params.get("options") or []:
            if isinstance(o, dict):  # the first of a kind: agents put the plainest one first
                options.setdefault(str(o.get("kind")), str(o.get("optionId")))
        # "Always" is kept in DAEX's own policy, never in the agent's settings, if it can be helped.
        yes = options.get("allow_once") or options.get("allow_always")
        no = options.get("reject_once") or options.get("reject_always")
        if self.turn is None or self.stopping.is_set():
            return None
        raw = call.get("rawInput")
        if self.mode == "read" and call.get("kind") == "switch_mode" and isinstance(raw, dict) and str(raw.get("plan") or "").strip():
            self.plan = str(raw["plan"])  # it would start on its plan now: here, the plan is what was asked for
            return no
        if self.servers and team_call(call):
            return yes
        request = gate.describe_agent(call, self.args.cwd)
        if request is None or await self.allowed(request):
            return yes
        self.refused = True
        return no

    def decide(self, request: gate.Request) -> tuple[str, dict | None]:
        return self.policy.decide(request, str(self.args.cwd), self.mode, str(self.args.project), self.grants)

    async def allowed(self, request: gate.Request) -> bool:
        verdict, rule = await asyncio.to_thread(self.decide, request)  # it may look up a web address
        by_mode = bool(rule and rule.get("mode"))
        if verdict != "ask":
            said = (("auto" if by_mode else "you allowed this kind" if rule.get("kinds") else "allowed by your rule") if verdict == "allow"
                    else "read only, so not done" if by_mode else "refused by your policy")
            self.status("approval", f"{said}: {request.summary}")
            return verdict == "allow"
        if self.turn is None or self.stopping.is_set():
            return False
        request_id, turn = events.new_id("a"), self.turn
        slot = self.waiting[request_id] = {"request": request, "answer": asyncio.get_running_loop().create_future()}
        why = gate.assess(request, str(self.args.cwd)) if self.mode == "auto" else ""
        expires = time.time() + self.policy.expire_after
        self.emit(events.APPROVAL_REQUEST, events.SYSTEM, id=request_id, turn=turn, tool=request.tool,
                  summary=request.summary, detail=request.detail + (f"\n(auto mode asks because {why})" if why else ""),
                  risk=request.risk, project=str(self.args.project), **gate.offer(request, str(self.args.cwd)),
                  expires=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires)))
        try:
            answer = await asyncio.wait_for(slot["answer"], self.policy.expire_after)
        except asyncio.TimeoutError:
            answer = {"decision": "expired", "by": "core"}
        finally:
            self.waiting.pop(request_id, None)
        by, yes = str(answer.get("by") or "local"), answer["decision"] == "approve"
        rule = self.policy.remember(request, str(self.args.project), by) if yes and answer.get("always") else None
        more = gate.granted(answer, request, str(self.args.cwd))
        if more:
            self.grants |= set(more["granted"]["ids"])
        self.emit(events.APPROVAL_DECISION, events.SYSTEM if by == "core" else events.USER, id=request_id, turn=turn,
                  decision={"approve": "approved", "deny": "denied"}.get(answer["decision"], answer["decision"]),
                  by=by, connection=answer.get("connection"), always=bool(rule), **more,
                  **({"reason": str(answer["reason"])[:500]} if answer.get("reason") else {}))
        return yes

    def answer(self, data: dict) -> str:
        """A client's decision. "" if taken; otherwise why it was refused."""
        if data.get("decision") not in ("approve", "deny") or not isinstance(data.get("id"), str):
            return "an approval.decision needs an id and a decision of approve or deny"
        slot = self.waiting.get(data["id"])
        if slot is None or slot["answer"].done():
            return f"approval {data['id']} is not waiting (answered, expired or stopped)"
        slot["answer"].set_result(data)
        return ""

    def settle(self, by: str, connection=None) -> None:
        """The waiting requests that the mode, or what the user allowed, leaves no question about."""
        for slot in self.waiting.values():
            verdict, _ = self.decide(slot["request"])
            if verdict != "ask" and not slot["answer"].done():
                slot["answer"].set_result({"decision": "approve" if verdict == "allow" else "deny", "by": by,
                                           "connection": connection})

    async def set_mode(self, data: dict) -> None:
        if data.get("mode") not in gate.MODES:
            return self.error("protocol", f"mode.set needs a mode: {', '.join(gate.MODES)}")
        self.mode, by = data["mode"], str(data.get("by") or "local")
        self.emit(events.SESSION_MODE, events.USER, mode=self.mode, by=by)
        self.settle(by, data.get("connection"))
        try:
            await self.apply_mode()
        except AgentGone:
            pass  # the turn says so

    def stop(self) -> None:
        self.stopping.set()
        for slot in self.waiting.values():
            if not slot["answer"].done():
                slot["answer"].set_result({"decision": "cancelled", "by": "core"})
        self.acp.notify("session/cancel", sessionId=self.id)

    # ---- a turn ----
    async def ask(self, turn: int, text: str, prompt: str) -> None:
        self.turn, self.words, self.plan, self.calls, self.shown, self.asked = turn, [], "", {}, set(), set()
        self.refused = False
        self.stopping.clear()
        if self.mode_trouble:
            self.status("approval", self.mode_trouble)
        if self.no_box:
            self.status("approval", self.no_box)
            self.no_box = ""
        self.status("thinking", "thinking")
        if not self.started:
            prompt = BRIEF.format(project=self.args.project.name, branch=self.args.branch, task=prompt) + (TALK if self.servers else "") + (BOXED if self.box else "")
        if self.mode == "read":
            prompt += "\n\n(This session is read only: look, and answer in words. Changes and commands that make them are refused.)"
        running = asyncio.ensure_future(self.acp.call("session/prompt", sessionId=self.id, prompt=[{"type": "text", "text": prompt}]))
        stopped = asyncio.ensure_future(self.stopping.wait())
        try:
            await asyncio.wait({running, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if not running.done():
                await asyncio.wait({running}, timeout=STOP_GRACE)
                if not running.done():
                    running.cancel()
                    raise AgentGone("it did not stop when told to, so it was ended")
            result = running.result()
            self.started = True
            if isinstance(u := result.get("usage"), dict):  # of this turn; what was read again from a cache is left out
                number = lambda k: u[k] if isinstance(u.get(k), (int, float)) else 0  # noqa: E731
                self.used(tokens=max(0, (number("totalTokens") or number("inputTokens") + number("outputTokens") + number("cachedReadTokens"))
                                     - number("cachedReadTokens")))
            self._save()  # only now: many agents keep no session that nothing was asked in
            reason = str(result.get("stopReason") or "end_turn")
            if self.stopping.is_set():
                return self.error("stopped", "stopped; what it had changed is still in its copy", turn)
            reply = plain("".join(self.words))
            if self.plan:
                reply, reason = "\n\n".join(x for x in (plain(self.plan), "(a plan only: this session is read only)") if x), "end_turn"
            elif reason == "cancelled":  # some end their turn when something is refused
                return self.error("stopped", f"{self.spec.title} ended its turn" + (" after something it asked for was refused" if self.refused else "")
                                  + "; what it had changed is still in its copy", turn)
            kept, said = await asyncio.to_thread(self.keep, text)
            self.emit(events.MESSAGE_FINAL, turn=turn, text="\n\n".join(x for x in (reply or "Done.", said) if x),
                      done=reason == "end_turn", reason=reason, turns=1, **({"changes": kept} if kept else {}))
        except RpcError as exc:
            self.error("model", f"{self.spec.title}: {explain(exc, self.spec)}", turn)
        except AgentGone as exc:
            self.error("stopped" if self.stopping.is_set() else "model", f"{self.spec.title}: {exc}", turn)
            raise
        finally:
            stopped.cancel()
            self.turn = None

    def keep(self, task: str) -> tuple[dict | None, str]:
        """Commit what the turn changed to the agent's branch, and say where it is."""
        if self.mode == "read":
            return None, ""
        return worktree.keep(self.args.project, self.args.cwd, self.args.branch, task, self.spec.title)

    # ---- events in ----
    async def read(self) -> None:
        # A thread reads stdin: asyncio cannot read a pipe it was given on every system.
        loop, lines = asyncio.get_running_loop(), asyncio.Queue()

        def pump() -> None:
            for line in sys.stdin.buffer:
                loop.call_soon_threadsafe(lines.put_nowait, line)
            loop.call_soon_threadsafe(lines.put_nowait, None)
        threading.Thread(target=pump, daemon=True).start()
        while (line := await lines.get()) is not None:
            if not line.strip():
                continue
            try:
                event = events.parse(line.decode(), internal=True)  # the Portal checked what a client sent
            except (events.ProtocolError, UnicodeDecodeError) as exc:
                self.error("protocol", str(exc))
                continue
            kind, data = event["type"], event["data"]
            if kind == events.MESSAGE_USER:
                self.turns += 1
                self.emit(events.MESSAGE_USER, events.USER, turn=self.turns, text=str(data.get("text", "")),
                          ref=data.get("ref"), connection=data.get("connection"))
                self.queue.put_nowait({"type": kind, "turn": self.turns, "text": str(data.get("text", "")), "prompt": events.with_notes(data)})
            elif kind == events.PORTAL_REPLY:
                waiting = self.requests.get(str(data.get("id")))
                if waiting and not waiting.done():
                    waiting.set_result(str(data.get("text") or ""))
            elif kind == events.SESSION_NEW:
                self.queue.put_nowait({"type": kind})
            elif kind == events.APPROVAL_DECISION:
                if refused := self.answer(data):
                    self.error("conflict", refused)
            elif kind == events.MODE_SET:
                asyncio.ensure_future(self.set_mode(data))
            elif kind == events.GRANTS_SET:
                self.grants = {k for k in data.get("kinds") or [] if k in gate.KINDS}
                self.settle(str(data.get("by") or "local"), data.get("connection"))
            elif kind == events.TURN_CONTROL and data.get("action") == "stop":
                if self.turn is not None and data.get("turn") in (None, self.turn):
                    self.stop()
                elif isinstance(data.get("turn"), int):
                    self.cancelled.add(data["turn"])
            elif kind != events.HELLO:
                self.error("unsupported", f"{self.spec.title} does not take {kind}: it stays with its copy of {self.args.project.name}")
        self.queue.put_nowait(None)  # the Portal lets it go

    async def serve(self) -> None:
        while (event := await self.queue.get()) is not None:
            if event["type"] == events.SESSION_NEW:
                await self.fresh()
                self.args.state.unlink(missing_ok=True)
                self.stream.conversation = events.new_id("c")
                self.emit(events.SESSION_RESET, events.SYSTEM, conversation=self.stream.conversation)
            elif event["turn"] in self.cancelled:
                self.error("stopped", "stopped before it started", event["turn"])
            else:
                await self.ask(event["turn"], event["text"], event["prompt"])

    async def run(self) -> int:
        reading = asyncio.ensure_future(self.read())
        try:
            try:
                await self.open()
            except (RpcError, AgentGone, OSError) as exc:
                why = self.spec.missing if isinstance(exc, FileNotFoundError) else ""
                self.error("fatal", f"{self.spec.title} {why}" if why else f"{self.spec.title} did not start: {explain(exc, self.spec)}"
                           + ("" if getattr(exc, "signed_out", False) else f" (daex agent check {self.spec.name} tries it again)"))
                return 1
            self.emit(events.HELLO, events.SYSTEM, session=self.stream.session, conversation=self.stream.conversation,
                      surface="worker", root=str(self.args.project), restored=int(self.restored),
                      hands=["read", "write", "run"], mode=self.mode,
                      agent={"name": self.spec.name, "title": self.spec.title, "model": self.model})
            serving, gone = asyncio.ensure_future(self.serve()), asyncio.ensure_future(self.acp.gone.wait())
            # `reading` ends the queue when stdin closes; a turn still running then is cut
            await asyncio.wait({serving, gone, reading}, return_when=asyncio.FIRST_COMPLETED)
            if gone.done() and not serving.done():
                await asyncio.wait({serving}, timeout=1)  # to say how its turn ended
            for task in (serving, reading):
                if task.done() and task.exception():
                    print(f"ended: {task.exception()!r}", file=sys.stderr)
            return 0
        finally:
            await self.acp.close()
            if self.box:
                self.box.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True)
    parser.add_argument("--cwd", type=Path, required=True, help="the agent's copy of the project")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--conversation", required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--mode", choices=gate.MODES, default="ask")
    parser.add_argument("--approvals", type=Path)
    parser.add_argument("--grants", default="")
    parser.add_argument("--turns-from", type=int, default=0)
    parser.add_argument("--talk", action="store_true", help="give it the tools that speak with the other agents (team_mcp.py)")
    args = parser.parse_args()
    spec = agents.find(args.agent)
    worker = Worker(args, spec or agents.AgentSpec(args.agent, args.agent, []))
    if spec is None:
        worker.error("fatal", f"there is no agent called {args.agent} in the config any more")
        return 1
    if not args.cwd.is_dir():
        worker.error("fatal", f"{spec.title}'s copy of the project is gone: {args.cwd}")
        return 1
    return asyncio.run(worker.run())


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # the thread of a commit still running must not hold it
