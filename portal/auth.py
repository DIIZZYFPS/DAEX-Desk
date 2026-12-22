"""Who is connecting (ADR-0003, section 9).

Local clients present the local token. Remote clients come over Tailscale: the Portal asks the
local Tailscale daemon who owns the connecting address (`tailscale whois`) and looks for a
device record. Anything else is refused. The Portal never listens beyond localhost and the
tailnet, and must not sit behind a reverse proxy, which would hide the real address.
"""

import asyncio
import hmac
import ipaddress
import json
import time
from dataclasses import dataclass, field

from .config import Device, load_devices

TAILNET = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]
WHOIS_TTL = 60.0
CLIENT_HEADER = "X-Daex-Client"
DISCORD = "discord"


@dataclass
class Caller:
    who: str  # "local", or the device's name
    may: set[str] = field(default_factory=lambda: {"chat", "read"})


class Refused(Exception):
    def __init__(self, status: int, reason: str, unknown: dict | None = None):
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.unknown = unknown  # a tailnet device with no record: {node, login, address}


def kind_of(address: str) -> str:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.is_loopback:
        return "local"
    if any(ip in net for net in TAILNET):
        return "tailnet"
    return "other"


def presented_token(headers, query: dict[str, list[str]]) -> str:
    """The token from `Authorization: Bearer ...`, or from ?token= for clients without headers."""
    auth = headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (query.get("token") or [""])[0]


class Gate:
    def __init__(self, token: str, whois=None):
        self.token = token
        self.whois = whois or tailscale_whois
        self._cache: dict[str, tuple[float, dict]] = {}

    async def check(self, address: str, headers, query: dict[str, list[str]]) -> Caller:
        kind = kind_of(address)
        if kind == "local":
            if hmac.compare_digest(presented_token(headers, query), self.token):
                # The bot runs on this machine, but speaks for people elsewhere: it says so, and what
                # it may do then depends on the place they speak in (places.py).
                if headers.get(CLIENT_HEADER, "").lower() == DISCORD:
                    return Caller(DISCORD, {"chat", "read", "approve", "manage"})
                return Caller("local", {"chat", "read", "approve", "manage"})
            raise Refused(401, "a local client must present the Portal's token")
        if kind == "tailnet":
            identity = await self._whois(address)
            device = match(identity, load_devices())
            if device is None:
                node = identity.get("node")
                if not node:
                    raise Refused(403, "Tailscale does not know this device")
                raise Refused(403, f"{node} is asking to connect: accept it in the DAEX TUI on the "
                                   f"desktop, or there run `python -m portal devices add {node}`",
                              {"node": node, "login": identity.get("login"), "address": address})
            return Caller(device.name, set(device.may))
        raise Refused(403, "only localhost and Tailscale addresses may connect")

    async def _whois(self, address: str) -> dict:
        hit = self._cache.get(address)
        if hit and time.monotonic() - hit[0] < WHOIS_TTL:
            return hit[1]
        identity = await self.whois(address)
        self._cache[address] = (time.monotonic(), identity)
        return identity


def match(identity: dict, devices: list[Device]) -> Device | None:
    node = (identity.get("node") or "").lower()
    names = {node, node.split(".")[0]} - {""}
    for device in devices:
        if device.node.lower() in names and (not device.login or device.login == identity.get("login")):
            return device
    return None


async def tailscale_whois(address: str) -> dict:
    """{"node": machine name, "login": the Tailscale user}, or {} if Tailscale does not know it."""
    import subprocess
    import sys
    no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        proc = await asyncio.create_subprocess_exec(
            "tailscale", "whois", "--json", address,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **no_window)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
        data = json.loads(out or b"{}")
    except (OSError, ValueError, asyncio.TimeoutError):
        return {}
    node = data.get("Node") or {}
    return {
        "node": node.get("ComputedName") or (node.get("Name") or "").split(".")[0],
        "login": (data.get("UserProfile") or {}).get("LoginName"),
    }


async def tailnet_addresses() -> list[str]:
    """This machine's Tailscale addresses, to listen on; none if Tailscale is not running."""
    import subprocess
    import sys
    no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        proc = await asyncio.create_subprocess_exec(
            "tailscale", "ip", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **no_window)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
    except (OSError, asyncio.TimeoutError):
        return []
    addresses = []
    for line in out.decode().split():
        try:
            if kind_of(line) == "tailnet":
                addresses.append(line)
        except ValueError:
            pass
    return addresses


async def tailnet_dns_name() -> tuple[str | None, str | None]:
    """This machine's Tailscale MagicDNS name and short hostname, or (None, None) if unavailable."""
    import subprocess
    import sys
    no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        proc = await asyncio.create_subprocess_exec(
            "tailscale", "status", "--json",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **no_window)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
        data = json.loads(out or b"{}")
    except (OSError, ValueError, asyncio.TimeoutError):
        return None, None
    self_node = data.get("Self") or {}
    dns = (self_node.get("DNSName") or "").strip().rstrip(".")
    short = (self_node.get("HostName") or "").strip() or (dns.split(".")[0] if dns else None)
    return (dns or None), (short or None)
