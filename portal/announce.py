"""Zero-dependency mDNS/DNS-SD responder for local Wi-Fi Portal discovery.

Advertises `_daex-portal._tcp.local.` on UDP multicast 224.0.0.251:5353 with the machine's
Tailscale MagicDNS name in the TXT record (`host=<name.tailnet.ts.net>`). The Android app's
NsdManager finds it automatically on the same Wi-Fi, saves the MagicDNS address, and keeps
connecting over Tailscale even after leaving home.

Never prevents the Portal from starting: any socket error is logged and skipped.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import struct

from .auth import tailnet_dns_name

log = logging.getLogger("portal.announce")

MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
SERVICE_TYPE = "_daex-portal._tcp.local."
BROWSE_TYPE = "_services._dns-sd._udp.local."
DEFAULT_TTL = 120

TYPE_A = 1
TYPE_PTR = 12
TYPE_TXT = 16
TYPE_SRV = 33
TYPE_ANY = 255
CLASS_IN = 1
CLASS_FLUSH = 0x8001


def encode_name(name: str) -> bytes:
    """Encodes a DNS name as length-prefixed labels ending with a zero byte."""
    parts = [p for p in name.rstrip(".").split(".") if p]
    out = bytearray()
    for part in parts:
        raw = part.encode("utf-8")[:63]
        out.append(len(raw))
        out.extend(raw)
    out.append(0)
    return bytes(out)


def decode_questions(packet: bytes) -> list[tuple[str, int]]:
    """Extracts `(qname_lower, qtype)` pairs from a DNS/mDNS packet; empty on malformed packets."""
    if len(packet) < 12:
        return []
    flags, qdcount = struct.unpack("!HH", packet[2:6])
    if flags & 0x8000:  # response, not a query
        return []
    offset = 12
    questions: list[tuple[str, int]] = []
    for _ in range(min(qdcount, 32)):
        labels: list[str] = []
        visited = 0
        while offset < len(packet) and visited < 64:
            length = packet[offset]
            offset += 1
            if length == 0:
                break
            if (length & 0xC0) == 0xC0:
                if offset >= len(packet):
                    return questions
                ptr = ((length & 0x3F) << 8) | packet[offset]
                offset += 1
                labels.extend(_follow_pointer(packet, ptr))
                break
            if offset + length > len(packet):
                return questions
            labels.append(packet[offset:offset + length].decode("utf-8", errors="ignore"))
            offset += length
            visited += 1
        if offset + 4 > len(packet):
            return questions
        qtype, _qclass = struct.unpack("!HH", packet[offset:offset + 4])
        offset += 4
        if labels:
            questions.append((".".join(labels).lower() + ".", qtype))
    return questions


def _follow_pointer(packet: bytes, offset: int, depth: int = 0) -> list[str]:
    if depth > 8 or offset >= len(packet):
        return []
    labels: list[str] = []
    while offset < len(packet):
        length = packet[offset]
        offset += 1
        if length == 0:
            break
        if (length & 0xC0) == 0xC0:
            if offset >= len(packet):
                break
            ptr = ((length & 0x3F) << 8) | packet[offset]
            labels.extend(_follow_pointer(packet, ptr, depth + 1))
            break
        if offset + length > len(packet):
            break
        labels.append(packet[offset:offset + length].decode("utf-8", errors="ignore"))
        offset += length
    return labels


def _rr(name: str, rtype: int, rclass: int, ttl: int, rdata: bytes) -> bytes:
    return encode_name(name) + struct.pack("!HHIH", rtype, rclass, ttl, len(rdata)) + rdata


def build_response(
    instance_name: str,
    magic_dns: str,
    port: int,
    lan_ip: str,
    ttl: int = DEFAULT_TTL,
) -> bytes:
    """Builds an mDNS response packet carrying PTR, SRV, TXT, and A records."""
    safe_instance = instance_name.replace(".", "-")[:60] or "daex-desk"
    full_service = f"{safe_instance}.{SERVICE_TYPE}"
    host_local = f"{safe_instance}.local."

    txt_items = [
        f"host={magic_dns}".encode("utf-8"),
        f"name={safe_instance}".encode("utf-8"),
        f"port={port}".encode("utf-8"),
    ]
    txt_rdata = b"".join(bytes([len(item)]) + item for item in txt_items if len(item) < 256)
    srv_rdata = struct.pack("!HHH", 0, 0, port) + encode_name(host_local)
    a_rdata = socket.inet_aton(lan_ip)

    answers = [
        _rr(BROWSE_TYPE, TYPE_PTR, CLASS_IN, ttl, encode_name(SERVICE_TYPE)),
        _rr(SERVICE_TYPE, TYPE_PTR, CLASS_IN, ttl, encode_name(full_service)),
        _rr(full_service, TYPE_SRV, CLASS_FLUSH, ttl, srv_rdata),
        _rr(full_service, TYPE_TXT, CLASS_FLUSH, ttl, txt_rdata),
        _rr(host_local, TYPE_A, CLASS_FLUSH, ttl, a_rdata),
    ]
    header = struct.pack("!HHHHHH", 0, 0x8400, 0, len(answers), 0, 0)
    return header + b"".join(answers)


def _detect_lan_ipv4() -> str | None:
    """Best-effort LAN IPv4 address for the mDNS A record (never 127.x)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return None


class _MdnsProtocol(asyncio.DatagramProtocol):
    def __init__(self, targets: set[str], payload: bytes):
        self._targets = targets
        self._payload = payload
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.transport:
            return
        questions = decode_questions(data)
        if any(qname in self._targets and qtype in (TYPE_PTR, TYPE_SRV, TYPE_TXT, TYPE_A, TYPE_ANY)
               for qname, qtype in questions):
            try:
                self.transport.sendto(self._payload, (MDNS_ADDR, MDNS_PORT))
            except OSError:
                pass


class PortalAnnouncer:
    """Lifecycle wrapper around the mDNS responder."""

    def __init__(self, transport: asyncio.DatagramTransport, goodbye: bytes):
        self._transport = transport
        self._goodbye = goodbye
        self._closed = False

    @classmethod
    async def start(cls, port: int) -> PortalAnnouncer | None:
        magic_dns, short_name = await tailnet_dns_name()
        if not magic_dns:
            return None
        lan_ip = _detect_lan_ipv4()
        if not lan_ip:
            return None
        instance = short_name or magic_dns.split(".")[0]
        safe = instance.replace(".", "-")[:60] or "daex-desk"
        payload = build_response(safe, magic_dns, port, lan_ip, ttl=DEFAULT_TTL)
        goodbye = build_response(safe, magic_dns, port, lan_ip, ttl=0)
        targets = {
            BROWSE_TYPE.lower(),
            SERVICE_TYPE.lower(),
            f"{safe}.{SERVICE_TYPE}".lower(),
            f"{safe}.local.".lower(),
        }

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind(("", MDNS_PORT))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan_ip))
            except OSError:
                pass
            mreq = struct.pack("4s4s", socket.inet_aton(MDNS_ADDR), socket.inet_aton(lan_ip))
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            except OSError:
                mreq_any = struct.pack("4sl", socket.inet_aton(MDNS_ADDR), socket.INADDR_ANY)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq_any)
            sock.setblocking(False)
            loop = asyncio.get_running_loop()
            transport, _proto = await loop.create_datagram_endpoint(
                lambda: _MdnsProtocol(targets, payload), sock=sock
            )
        except OSError as exc:
            sock.close()
            log.info("mDNS advertisement unavailable: %s", exc)
            return None

        announcer = cls(transport, goodbye)
        # Send two unsolicited announcements so listening phones see it immediately.
        for _ in range(2):
            try:
                transport.sendto(payload, (MDNS_ADDR, MDNS_PORT))
            except OSError:
                break
        log.info("advertising %s (%s:%s) via mDNS on %s", safe, magic_dns, port, lan_ip)
        return announcer

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._transport.sendto(self._goodbye, (MDNS_ADDR, MDNS_PORT))
        except OSError:
            pass
        self._transport.close()
