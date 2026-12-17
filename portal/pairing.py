"""Devices that asked to connect and are not known yet (ADR-0003, section 9).

An unknown device on the tailnet is still refused, but its knock is kept here and shown to
this machine's clients (the TUI asks "diizzy wants to connect"), so letting a phone in takes a
key instead of a command typed with its exact machine name. A device the user turned away is
not asked about again for an hour; a request no device repeats for ten minutes is dropped (the
phone knocks every 15 seconds while its Desk screen is open).
"""

import time
from dataclasses import dataclass, field

FORGET_AFTER = 600.0
DENIED_FOR = 3600.0


@dataclass
class Knock:
    node: str
    login: str | None
    address: str
    first: float = field(default_factory=time.time)
    last: float = field(default_factory=time.time)

    def data(self) -> dict:
        return {"node": self.node, "login": self.login, "address": self.address,
                "first": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.first))}


class Pairing:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.waiting: dict[str, Knock] = {}
        self.denied: dict[str, float] = {}

    def knock(self, node: str, login: str | None, address: str) -> Knock | None:
        """Note a refused device. Returns the request when it is new, to be shown."""
        now = self.clock()
        key = node.lower()
        if self.denied.get(key, 0) > now:
            return None
        self.denied.pop(key, None)
        known = self.waiting.get(key)
        if known:
            known.last, known.address, known.login = now, address, login
            return None
        knock = self.waiting[key] = Knock(node, login, address, now, now)
        return knock

    def is_denied(self, node: str) -> bool:
        return self.denied.get(node.lower(), 0) > self.clock()

    def pending(self) -> list[Knock]:
        return sorted(self.waiting.values(), key=lambda k: k.first)

    def take(self, node: str) -> Knock | None:
        """The request, no longer waiting (allowed, or settled elsewhere)."""
        return self.waiting.pop(node.lower(), None)

    def deny(self, node: str) -> Knock | None:
        self.denied[node.lower()] = self.clock() + DENIED_FOR
        return self.take(node)

    def stale(self) -> list[Knock]:
        """Requests no device repeated lately: removed and returned."""
        cutoff = self.clock() - FORGET_AFTER
        gone = [k for k in self.waiting.values() if k.last < cutoff]
        for k in gone:
            self.waiting.pop(k.node.lower(), None)
        return gone
