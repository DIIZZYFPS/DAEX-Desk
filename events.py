"""The DAEX event protocol, v1 (ADR-0003): the envelope, and the events core and clients send.

The schema in schema/v1/events.json is the source of truth; this module builds events that
match it. Every event the core sends is an envelope:

    {"v": 1, "id": 7, "ts": "...", "stream": "session:s_1f3a",
     "scope": {"conversation": "c_9a2", "visibility": "private"},
     "actor": {"kind": "icarus", "name": "Icarus"}, "type": "status", "data": {...}}

`id` grows by one per event on a stream, so a client can drop repeats. Clients send
{"v": 1, "type": ..., "data": {...}}; the core numbers only what it sends.
"""

import json
import secrets
import threading
from datetime import datetime, timezone

V = 1

# Client to core.
HELLO = "hello"
MESSAGE_USER = "message.user"
TURN_CONTROL = "turn.control"
APPROVAL_DECISION = "approval.decision"
SESSION_NEW = "session.new"  # DAEX addition: forget the conversation
PROJECT_OPEN = "project.open"  # DAEX addition: open one of the user's projects, or none
MODE_SET = "mode.set"  # DAEX addition: read, ask or auto (gate.MODES), from now on
DEVICE_DECISION = "device.decision"  # DAEX addition: let a device connect (this machine only)
SESSION_RENAME = "session.rename"  # DAEX addition: call a session something else (this machine only)
DEVICE_SET = "device.set"  # DAEX addition: what a paired device may do, or remove it (this machine only)
SESSION_DELETE = "session.delete"  # DAEX addition: erase a session (this machine only)
WORKER_START = "worker.start"  # DAEX addition: hand a task to another agent (agents.py)
WORKER_LAND = "worker.land"  # DAEX addition: bring a worker's branch into the project's
TEAM_OPEN = "team.open"  # DAEX addition: follow the project's channel too, or no longer
TEAM_SAY = "team.say"  # DAEX addition: the user says something on it, to one agent
BUDGET_SET = "budget.set"  # DAEX addition: how much this chat's agents may use (budget.py), or ask how much they did
# Between the Portal and the process that answers; never taken from a client, nor sent to one.
PORTAL_REQUEST = "portal.request"  # Icarus asks for something about workers (portal/team.py)
PORTAL_REPLY = "portal.reply"
TEAM_DELIVER = "team.deliver"  # reports from workers, which begin a turn
WORKER_USAGE = "worker.usage"  # tokens and cost that an agent used since it last said
GRANTS_SET = "grants.set"  # the kinds of request (gate.KINDS) the user allowed this session
INTERNAL = {PORTAL_REPLY, TEAM_DELIVER, GRANTS_SET}
# Handled the moment they arrive, even mid-turn; everything else waits for the running turn.
CONTROL = {TURN_CONTROL, APPROVAL_DECISION, MODE_SET, PORTAL_REPLY, GRANTS_SET}
CLIENT_TYPES = {HELLO, MESSAGE_USER, TURN_CONTROL, APPROVAL_DECISION, SESSION_NEW, PROJECT_OPEN,
                DEVICE_DECISION, DEVICE_SET, SESSION_RENAME, MODE_SET, SESSION_DELETE, WORKER_START, WORKER_LAND, TEAM_OPEN, TEAM_SAY, BUDGET_SET}

# Core to client (and message.user, echoed to every connection with the session's turn).
STATUS = "status"
MESSAGE_FINAL = "message.final"
ERROR = "error"
SESSION_RESET = "session.reset"  # DAEX addition: the conversation was forgotten
APPROVAL_REQUEST = "approval.request"  # and approval.decision, echoed with who answered
SESSION_PROJECT = "session.project"  # DAEX addition: the project open in the conversation changed
SESSION_MODE = "session.mode"  # DAEX addition: the permission mode, and who changed it
WORKER_STATUS = "worker.status"  # ADR-0003: a worker started, failed to, or its work landed
TEAM_MESSAGE = "team.message"  # ADR-0003: said between agents, on the project's stream
TEAM_REPORT = "team.report"  # DAEX addition: workers reported, and Icarus reads it as a turn
TEAM_CHANNEL = "team.channel"  # DAEX addition: the answer to team.open; what was said follows
DEVICE_REQUEST = "device.request"  # DAEX addition: an unknown device asked to connect

ICARUS = {"kind": "icarus", "name": "Icarus"}
SYSTEM = {"kind": "system", "name": "core"}
USER = {"kind": "user", "name": "user"}

# Why a turn ended unfinished (message.final's reason), for whoever waits for its result. The last
# three are ACP's words for the same things.
_LENGTH = ("Its reply was cut off at the most one reply may have, even after it tried smaller parts. "
           "Smaller tasks help, or a higher maxOutput for the model.")
_STEPS = "It used all the steps it may take, and can be told to go on."
UNFINISHED = {
    "length": _LENGTH,
    "max_turns": _STEPS,
    "over_budget": "The conversation no longer fits its token budget. A new one starts afresh.",
    "empty": "The model answered with nothing.",
    "max_tokens": _LENGTH,
    "max_turn_requests": _STEPS,
    "refusal": "The model declined to go on.",
}


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(4)}"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Stream:
    """Numbers and stamps the events of one session. Safe to use from several threads."""

    def __init__(self, session: str, conversation: str):
        self.session = session
        self.conversation = conversation
        self._next = 1
        self._lock = threading.Lock()

    def event(self, kind: str, data: dict, actor: dict = ICARUS) -> dict:
        with self._lock:
            number, self._next = self._next, self._next + 1
        return {
            "v": V,
            "id": number,
            "ts": now(),
            "stream": f"session:{self.session}",
            "scope": {"conversation": self.conversation, "visibility": "private"},
            "actor": actor,
            "type": kind,
            "data": data,
        }


def with_notes(data: dict) -> str:
    """A question's text, with what the Portal adds for the one who answers: `about`, and the notes
    other agents left for it since its last turn. They are kept apart from the text so that the
    record shows what the user wrote."""
    text, notes = str(data.get("text", "")), [n for n in data.get("notes") or [] if isinstance(n, dict)]
    if data.get("about"):
        text += f"\n\n[{data['about']}]"
    if not notes:
        return text
    said = "\n".join(f"- {n.get('from')}: {n.get('text')}" for n in notes)
    return f"{text}\n\n[Left for you by other agents on this project, not by the user:]\n{said}"


class ProtocolError(ValueError):
    pass


def parse(line: str, internal: bool = False) -> dict:
    """One client event from one line of JSON. Raises ProtocolError if it is not one.
    `internal`: the line comes from the Portal itself, which may send the INTERNAL ones."""
    try:
        event = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"not JSON: {exc.msg}") from exc
    if not isinstance(event, dict):
        raise ProtocolError("an event is a JSON object")
    if event.get("v") != V:
        raise ProtocolError(f"unsupported version {event.get('v')!r}, expected {V}")
    if event.get("type") not in CLIENT_TYPES and not (internal and event.get("type") in INTERNAL):
        raise ProtocolError(f"unknown event type {event.get('type')!r}")
    if not isinstance(event.get("data"), dict):
        raise ProtocolError("data must be an object")
    return event
