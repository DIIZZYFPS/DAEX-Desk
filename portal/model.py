"""The desktop's model, lent to paired devices (ADR-0001: the Host Link's model endpoint).

The phone can run its own harness (its tools, memory and documents) on the desktop's model.
It used to reach llama-server directly, which meant llama-server listening beyond localhost to
anyone. Here the Portal carries it instead: an OpenAI-compatible endpoint on the port after
the Portal's own, behind the same check as the stream (the local token, or a Tailscale device
record with `chat`), passing requests through to the model server untouched, streaming included.

    GET  /v1/models              the model the desktop serves
    POST /v1/chat/completions    a completion, streamed or not (llama-server's own options pass)
    GET  /props                  only the context size, as llama-server reports it

A device finds it with `GET /v1/model` on the Portal's port, which answers with the base URL
to use and what the model is. Stateless: each request carries its own history, and nothing is
logged but who used it. The model has one slot on this desktop, so a phone's request waits
for the agent's and takes over the slot's cache, which the agent then recomputes.

The stream's WebSocket server only serves GET requests, so this is a small HTTP/1.1 proxy of
its own: one request per connection, Content-Length bodies, the answer piped back as it comes.
"""

import asyncio
import json
import logging
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .auth import Refused

log = logging.getLogger("portal")

MAX_HEAD = 64 * 1024
MAX_BODY = 16 * 1024 * 1024  # a long history, or images for a vision model
ROUTES = {("GET", "/v1/models"), ("POST", "/v1/chat/completions"), ("GET", "/props")}


class ModelProxy:
    def __init__(self, gate, upstream, knocked=None):
        """`upstream()` gives the model server's /v1 URL (read each time: setup may change it);
        `knocked(unknown)` notes a device with no record, as the stream does."""
        self.gate = gate
        self.upstream = upstream
        self.knocked = knocked or (lambda unknown: None)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._handle(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    async def _handle(self, reader, writer) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        if len(head) > MAX_HEAD:
            return await _reply(writer, 431, {"error": "headers too large"})
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
        except ValueError:
            return await _reply(writer, 400, {"error": "bad request line"})
        headers = Headers(lines[1:])
        url = urlsplit(target)
        address = writer.get_extra_info("peername")[0]
        try:
            caller = await self.gate.check(address, headers, parse_qs(url.query))
        except Refused as exc:
            reason = (self.knocked(exc.unknown) if exc.unknown else None) or exc.reason
            return await _reply(writer, exc.status, {"error": reason})
        if "chat" not in caller.may:
            return await _reply(writer, 403, {"error": f"{caller.who} may not use the model"})
        if (method, url.path) not in ROUTES:
            return await _reply(writer, 404, {"error": "not found: the model endpoint serves "
                                                       "GET /v1/models, POST /v1/chat/completions, GET /props"})
        body = b""
        if method == "POST":
            if "chunked" in headers.get("Transfer-Encoding", "").lower():
                return await _reply(writer, 411, {"error": "send a Content-Length"})
            size = int(headers.get("Content-Length") or 0)
            if size > MAX_BODY:
                return await _reply(writer, 413, {"error": "request too large"})
            body = await reader.readexactly(size)
        base = urlsplit(self.upstream())
        if base.scheme != "http" or not base.hostname:
            return await _reply(writer, 502, {"error": "the model is not served over plain http here"})
        if url.path == "/props":
            return await self._props(writer, base)
        if url.path == "/v1/chat/completions":
            log.info("%s uses the model", caller.who)
        path = base.path.rstrip("/") + url.path.removeprefix("/v1")
        await self._pipe(writer, base, method, path, body, headers)

    async def _pipe(self, writer, base, method, path, body, headers) -> None:
        """Send the request on and pipe the answer back as it arrives (SSE included)."""
        try:
            up_reader, up_writer = await asyncio.open_connection(base.hostname, base.port or 80)
        except OSError as exc:
            return await _reply(writer, 502, {"error": f"the model server is not answering: {exc}"})
        try:
            head = [f"{method} {path} HTTP/1.1", f"Host: {base.netloc}", "Connection: close",
                    f"Accept: {headers.get('Accept') or '*/*'}"]
            if body:
                head += [f"Content-Type: {headers.get('Content-Type') or 'application/json'}",
                         f"Content-Length: {len(body)}"]
            up_writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)
            await up_writer.drain()
            while chunk := await up_reader.read(65536):
                writer.write(chunk)
                await writer.drain()  # a phone that went away ends it here, and the server stops
        finally:
            up_writer.close()

    async def _props(self, writer, base) -> None:
        n_ctx = await context_size(base.geturl())
        settings = {"n_ctx": n_ctx} if n_ctx else {}
        await _reply(writer, 200, {"default_generation_settings": settings})


class Headers:
    def __init__(self, lines: list[str]):
        self._h: dict[str, str] = {}
        for line in lines:
            if ":" in line:
                k, v = line.split(":", 1)
                self._h[k.strip().lower()] = v.strip()

    def get(self, key: str, default=None):
        return self._h.get(key.lower(), default)


async def _reply(writer, status: int, body: dict) -> None:
    text = json.dumps(body) + "\n"
    reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
              404: "Not Found", 411: "Length Required", 413: "Payload Too Large",
              431: "Request Header Fields Too Large", 502: "Bad Gateway"}.get(status, "Error")
    writer.write((f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
                  f"Content-Length: {len(text.encode())}\r\nConnection: close\r\n\r\n{text}").encode())
    await writer.drain()


async def _get_json(url: str) -> dict | None:
    """A small GET to the model server, off the event loop."""
    import urllib.request

    def get():
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return json.load(r)
        except (OSError, ValueError):
            return None
    return await asyncio.to_thread(get)


async def context_size(v1: str) -> int | None:
    props = await _get_json(v1.rstrip("/").removesuffix("/v1") + "/props")
    try:
        return int(props["default_generation_settings"]["n_ctx"])
    except (TypeError, KeyError, ValueError):
        return None


async def describe(v1: str) -> dict:
    """What the model is, for discovery: its name and context, or why it is not there."""
    models = await _get_json(v1.rstrip("/") + "/models")
    if models is None:
        return {"ready": False, "error": "the model server is not answering"}
    name = None
    try:
        name = (models.get("data") or [{}])[0].get("id") or (models.get("models") or [{}])[0].get("model")
    except (AttributeError, IndexError):
        pass
    return {"ready": True, "model": name, "name": short_name(name), "n_ctx": await context_size(v1)}


def short_name(model: str | None) -> str | None:
    """What to call it on a screen: llama-server names a model by its file path."""
    if not model:
        return None
    name = re.sub(r"-\d{5}-of-\d{5}$", "", Path(model).name.removesuffix(".gguf"))
    return name or model
