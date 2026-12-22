"""Tests for zero-dependency mDNS Portal discovery announcements."""

import struct

from portal.announce import (
    BROWSE_TYPE,
    CLASS_IN,
    DEFAULT_TTL,
    SERVICE_TYPE,
    TYPE_PTR,
    build_response,
    decode_questions,
    encode_name,
)


def _make_query(name: str, qtype: int = TYPE_PTR) -> bytes:
    header = struct.pack("!HHHHHH", 0, 0x0000, 1, 0, 0, 0)
    return header + encode_name(name) + struct.pack("!HH", qtype, CLASS_IN)


def test_encode_and_decode_query():
    packet = _make_query(SERVICE_TYPE, TYPE_PTR)
    assert decode_questions(packet) == [(SERVICE_TYPE, TYPE_PTR)]


def test_decode_ignores_responses():
    response = build_response("cyb3rd3ck-v-2", "cyb3rd3ck-v-2.tail711cb2.ts.net", 8795, "192.168.1.50")
    assert decode_questions(response) == []


def test_build_response_contains_magic_dns_and_port():
    response = build_response("cyb3rd3ck-v-2", "cyb3rd3ck-v-2.tail711cb2.ts.net", 8795, "192.168.1.50")
    flags, qdcount, ancount = struct.unpack("!HHH", response[2:8])
    assert flags == 0x8400
    assert qdcount == 0
    assert ancount == 5
    assert b"host=cyb3rd3ck-v-2.tail711cb2.ts.net" in response
    assert b"name=cyb3rd3ck-v-2" in response
    assert b"port=8795" in response
    assert encode_name(BROWSE_TYPE) in response
    assert encode_name(SERVICE_TYPE) in response


def test_build_goodbye_uses_zero_ttl():
    live = build_response("box", "box.tail.ts.net", 8795, "192.168.1.10", ttl=DEFAULT_TTL)
    bye = build_response("box", "box.tail.ts.net", 8795, "192.168.1.10", ttl=0)
    assert len(live) == len(bye)
    assert live != bye
