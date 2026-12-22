"""The model servers the agent talks to: one interface, an adapter per kind of API.

    make(spec) -> Provider          spec: daexconfig.model_for(cfg, role), or a dict like it
    provider.chat(messages, tools, temperature=, max_tokens=) -> harness.Reply
    provider.context_size() -> int | None
    provider.models() -> list[str]

The agent keeps its conversation in the OpenAI chat format (harness.py); each adapter turns it
into its API's own at the edge, and a reply back into a harness.Reply.

- OpenAIProvider: any OpenAI-compatible /v1/chat/completions: llama.cpp, Ollama, vLLM,
  LM Studio, OpenAI, OpenRouter, Groq... llama.cpp's extras (its /props context, `timings`,
  `reasoning_content`) are used when the server has them.
- AnthropicProvider: the Messages API. Assistant turns keep the API's thinking blocks in a
  private `_raw` field of the message, sent back only while everything before them is as it was
  (see _thinking_suffix); automatic prompt caching is on.

Keys starting with "_" in a message are this program's own and are never sent to a server.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


def _fetch_json(request: urllib.request.Request, timeout: float):
    if sys.platform != "win32":
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    import threading
    box: list = []
    done = threading.Event()
    def run():
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                box.append(("ok", json.load(response)))
        except BaseException as exc:
            box.append(("err", exc))
        finally:
            done.set()
    threading.Thread(target=run, daemon=True).start()
    while not done.wait(0.1):
        pass  # wakes every 100ms on Windows so _thread.interrupt_main() raises KeyboardInterrupt promptly
    kind, val = box[0]
    if kind == "err":
        raise val
    return val

import daexconfig
from harness import REPLY_TOKENS, Reply, ToolCall

RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}
RETRIES = 3  # after the first try, for a hosted server; a local one is tried twice
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_MAX_OUTPUT = 32_000  # thinking counts toward it; only what is used is billed
USER_AGENT = "daex-desk"


class ProviderError(ConnectionError):
    """A request that failed: `status` is the HTTP status (None: no answer), `retryable` whether
    trying again later could help. A ConnectionError, as the agent's callers expect."""

    def __init__(self, message: str, status: int | None = None, retryable: bool = False,
                 kind: str = ""):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.kind = kind  # "auth", "unreachable", "limit", "refused", "bad_request"


@dataclass
class Usage:
    input: int = 0  # prompt tokens, cached ones included
    cached: int = 0
    output: int = 0
    requests: int = 0

    def add(self, input_: int, cached: int, output: int) -> None:
        self.input += input_
        self.cached += cached
        self.output += output
        self.requests += 1

    def as_dict(self) -> dict:
        return {"input": self.input, "cached": self.cached, "output": self.output}


@dataclass
class Provider:
    url: str
    model: str = ""
    key: str | None = None
    name: str = ""
    context: int = 0  # configured; 0: ask the server, or what is known of the model
    max_output: int = 0
    headers: dict = field(default_factory=dict)
    timeout: float = 300.0
    usage: Usage = field(default_factory=Usage)
    kind = ""

    @property
    def local(self) -> bool:
        return daexconfig.is_local(self.url)

    def describe(self) -> dict:
        return {"provider": self.name or self.kind, "kind": self.kind,
                "model": self.model or None, "local": self.local}

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             temperature: float | None = 0.7, max_tokens: int = 4096) -> Reply:
        raise NotImplementedError

    def context_size(self) -> int | None:
        raise NotImplementedError

    def models(self) -> list[str]:
        raise NotImplementedError

    # ---- HTTP ----
    def _request(self, method: str, url: str, body: dict | None, headers: dict,
                 timeout: float | None = None, retries: int | None = None) -> dict:
        """JSON in, JSON out, retrying what a later try could fix (rate limits, overload)."""
        data = json.dumps(body).encode() if body is not None else None
        retries = (RETRIES if not self.local else 1) if retries is None else retries
        for attempt in range(retries + 1):
            request = urllib.request.Request(
                url, data=data, method=method,
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT,
                         **self.headers, **headers})
            try:
                return _fetch_json(request, timeout or self.timeout)
            except urllib.error.HTTPError as exc:
                error = self._http_error(exc)
                wait = _retry_after(exc.headers, attempt)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                error = ProviderError(f"{self._where()} unreachable: {reason}", None, True,
                                      "unreachable")
                wait = 1.0 * (attempt + 1)
            except ValueError as exc:
                raise ProviderError(f"{self._where()} answered with something not JSON: {exc}",
                                    None, False, "bad_request") from exc
            if not error.retryable or attempt == retries:
                raise error
            time.sleep(wait)  # a stop (KeyboardInterrupt) ends the wait too
        raise AssertionError("unreachable")

    def _http_error(self, exc: urllib.error.HTTPError) -> ProviderError:
        try:
            detail = exc.read().decode(errors="replace")[:800]
        except OSError:
            detail = ""
        finally:
            exc.close()
        message = _error_message(detail) or detail or exc.reason
        status = exc.code
        if status in (401, 403):
            return ProviderError(f"{self._where()} refused the key ({status}): {message}", status,
                                 False, "auth")
        if status == 429:
            return ProviderError(f"{self._where()} is rate limiting ({status}): {message}", status,
                                 True, "limit")
        return ProviderError(f"{self._where()} returned {status}: {message}", status,
                             status in RETRY_STATUS, "bad_request" if status < 500 else "")

    def _where(self) -> str:
        return self.name or self.url


def _retry_after(headers, attempt: int) -> float:
    try:
        wait = float(headers.get("retry-after") or 0)
    except (TypeError, ValueError):
        wait = 0.0
    return min(30.0, wait or 2.0 ** attempt)


def _error_message(detail: str) -> str | None:
    try:
        body = json.loads(detail)
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("type") or "") or None
    return str(error) if error else None


# ---------- OpenAI-compatible ----------
class OpenAIProvider(Provider):
    kind = "openai"

    def __init__(self, *args, send_reasoning: bool | None = None, **kw):
        super().__init__(*args, **kw)
        self.url = self.url.rstrip("/")
        # llama.cpp's chat templates want the reasoning back; hosted servers may refuse the field.
        self.send_reasoning = self.local if send_reasoning is None else send_reasoning
        self._most = 0  # tokens a reply may have, learned from a server that refused more

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    def chat(self, messages, tools=None, temperature=0.7, max_tokens=4096) -> Reply:
        body: dict = {
            "model": self.model or "local-model",
            "messages": [self._outgoing(m) for m in messages],
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            body["temperature"] = temperature
        if tools:
            body["tools"] = tools
        if self._most:
            body["max_tokens"] = min(max_tokens, self._most)
        try:
            answer = self._request("POST", f"{self.url}/chat/completions", body, self._auth())
        except ProviderError as exc:  # some models write less than others, and refuse to be asked for more
            if exc.status not in (400, 422) or body["max_tokens"] <= REPLY_TOKENS or "token" not in str(exc).lower():
                raise
            body["max_tokens"] = REPLY_TOKENS
            answer = self._request("POST", f"{self.url}/chat/completions", body, self._auth())
            self._most = REPLY_TOKENS
        return self._reply(answer)

    def _outgoing(self, message: dict) -> dict:
        out = {k: v for k, v in message.items() if not k.startswith("_")}
        if not self.send_reasoning:
            out.pop("reasoning_content", None)
        return out

    def _reply(self, body: dict) -> Reply:
        try:
            choice = body["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"{self._where()} answered without a reply: {str(body)[:300]}",
                                None, False, "bad_request") from exc
        usage = body.get("usage") or {}
        timings = body.get("timings") or {}  # llama.cpp: what was recomputed, and how fast
        prompt = int(usage.get("prompt_tokens") or 0)
        cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        output = int(usage.get("completion_tokens") or 0)
        self.usage.add(prompt, cached, output)
        finish = choice.get("finish_reason") or "stop"
        calls = [ToolCall(c.get("id") or f"call_{i}", c["function"]["name"],
                          c["function"].get("arguments") or "{}")
                 for i, c in enumerate(message.get("tool_calls") or [])]
        if calls and finish == "stop":
            finish = "tool_calls"  # some servers say stop for a reply that calls tools
        return Reply(
            content=message.get("content") or "",
            reasoning=message.get("reasoning_content") or message.get("reasoning") or "",
            tool_calls=calls,
            finish_reason=finish,
            prompt_tokens=prompt,
            completion_tokens=output,
            recomputed=int(timings.get("prompt_n") or 0),
            prefill_ms=float(timings.get("prompt_ms") or 0.0),
        )

    def context_size(self) -> int | None:
        if self.context:
            return self.context
        base = self.url.removesuffix("/v1")
        try:  # llama.cpp: the context one request may use (per slot)
            props = self._request("GET", f"{base}/props", None, self._auth(), timeout=5, retries=0)
            n_ctx = int(props["default_generation_settings"]["n_ctx"])
            return n_ctx if n_ctx > 0 else None
        except (ProviderError, KeyError, TypeError, ValueError):
            pass
        try:  # OpenRouter and some others list it with the model
            for m in self._request("GET", f"{self.url}/models", None, self._auth(), timeout=5,
                                   retries=0).get("data") or []:
                if m.get("id") == self.model and m.get("context_length"):
                    return int(m["context_length"])
        except (ProviderError, TypeError, ValueError, AttributeError):
            pass
        return None

    def models(self) -> list[str]:
        body = self._request("GET", f"{self.url}/models", None, self._auth(), timeout=10, retries=0)
        listed = body.get("data") or body.get("models") or []
        strip_prefix = "generativelanguage.googleapis.com" in self.url
        out = []
        for m in listed:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or m.get("model") or m.get("name"))
            if strip_prefix:
                mid = mid.removeprefix("models/")
            out.append(mid)
        return out


# ---------- Anthropic ----------
KNOWN_CONTEXT = [  # when the Models API does not say (older keys, other gateways)
    (re.compile(r"claude-(opus|sonnet|haiku|fable|mythos)-[5-9]"), 1_000_000),
    (re.compile(r"claude-(opus|sonnet)-4-[6-9]"), 1_000_000),
    (re.compile(r"claude-"), 200_000),
]


class AnthropicProvider(Provider):
    kind = "anthropic"

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.url = (self.url or daexconfig.ANTHROPIC_URL).rstrip("/").removesuffix("/v1")
        self._context: int | None = None

    def _auth(self) -> dict:
        return {"x-api-key": self.key or "", "anthropic-version": ANTHROPIC_VERSION}

    def chat(self, messages, tools=None, temperature=None, max_tokens=4096) -> Reply:
        if not self.key:
            raise ProviderError(f"{self._where()} has no key: add one with `daex config provider "
                                f"add` or in secrets.json", None, False, "auth")
        system, converted, fingerprints = convert(messages, tools)
        body = self._body(system, converted, tools, max_tokens)
        try:
            answer = self._request("POST", f"{self.url}/v1/messages", body, self._auth())
        except ProviderError as exc:
            # A thinking block the API will not take back (its conversation changed in a way
            # the fingerprints missed): the turn goes on without the earlier reasoning.
            if exc.status != 400 or "thinking" not in str(exc).lower() or not _has_thinking(converted):
                raise
            converted = _without_thinking(converted)
            body = self._body(system, converted, tools, max_tokens)
            answer = self._request("POST", f"{self.url}/v1/messages", body, self._auth())
        return self._reply(answer, fingerprints[-1], _last_thinking(converted))

    def _body(self, system: str, converted: list[dict], tools, max_tokens: int) -> dict:
        body: dict = {
            "model": self.model,
            # Thinking shares this limit with the answer: the harness's reserve is for the
            # answer alone, and only what is used is billed.
            "max_tokens": max(max_tokens, self.max_output or ANTHROPIC_MAX_OUTPUT),
            "messages": converted,
            "cache_control": {"type": "ephemeral"},  # automatic caching: the breakpoint moves along
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [_tool(t) for t in tools]
        return body

    def _reply(self, body: dict, prefix: str, after: str | None) -> Reply:
        blocks = body.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        thinking = [b for b in blocks if b.get("type") in ("thinking", "redacted_thinking")]
        calls = [ToolCall(b["id"], b["name"], json.dumps(b.get("input") or {}))
                 for b in blocks if b.get("type") == "tool_use"]
        usage = body.get("usage") or {}
        cached = int(usage.get("cache_read_input_tokens") or 0)
        prompt = int(usage.get("input_tokens") or 0) + cached + int(
            usage.get("cache_creation_input_tokens") or 0)
        output = int(usage.get("output_tokens") or 0)
        self.usage.add(prompt, cached, output)
        stop = body.get("stop_reason") or "end_turn"
        finish = {"tool_use": "tool_calls", "max_tokens": "length",
                  "model_context_window_exceeded": "length"}.get(stop, "stop")
        reply = Reply(content=text, reasoning="", tool_calls=calls, finish_reason=finish,
                      prompt_tokens=prompt, completion_tokens=output)
        if thinking:
            # The reply as the API gave it, what came before it, and the thinking it followed:
            # its thinking is sent back only while all of that holds (convert).
            reply.raw = {"anthropic": {"content": blocks, "prefix": prefix, "after": after}}
        if stop == "refusal" and not text:
            reply.content = "(the model declined to answer this)"
        return reply

    def context_size(self) -> int | None:
        if self.context:
            return self.context
        if self._context is None:
            try:
                info = self._request("GET", f"{self.url}/v1/models/{self.model}", None,
                                     self._auth(), timeout=10, retries=0)
                self._context = int(info.get("max_input_tokens") or 0) or None
            except (ProviderError, TypeError, ValueError):
                self._context = None
            if self._context is None:
                self._context = next((n for pattern, n in KNOWN_CONTEXT
                                      if pattern.match(self.model or "")), None)
        return self._context

    def models(self) -> list[str]:
        body = self._request("GET", f"{self.url}/v1/models?limit=100", None, self._auth(),
                             timeout=10, retries=0)
        return [str(m.get("id")) for m in body.get("data") or [] if isinstance(m, dict)]


def _signature(block: dict) -> str | None:
    return block.get("signature") or block.get("data")


def _last_thinking(converted: list[dict]) -> str | None:
    """The signature of the last thinking block sent: the one a reply's thinking follows."""
    for m in reversed(converted):
        for b in reversed(m["content"]):
            if b.get("type") in ("thinking", "redacted_thinking"):
                return _signature(b)
    return None


def _tool(schema: dict) -> dict:
    f = schema.get("function", schema)
    return {"name": f["name"], "description": f.get("description", ""),
            "input_schema": f.get("parameters") or {"type": "object", "properties": {}}}


_ID = re.compile(r"[^a-zA-Z0-9_-]")


def _tool_id(raw: str) -> str:
    """Tool call ids the Messages API accepts, the same for a call and its result."""
    return _ID.sub("_", raw or "call")[:64] or "call"


def convert(messages: list[dict], tools: list[dict] | None = None
            ) -> tuple[str, list[dict], list[str]]:
    """OpenAI-format messages as (system, Messages API messages, fingerprints).

    fingerprints[i] is a hash of everything before the i-th assistant message, and the last one
    of everything sent: what a reply to this request will be about. Thinking blocks are sent
    back with an assistant message only while its fingerprint still matches the one stored with
    it, and only as an unbroken run up to the newest (the API checks both)."""
    system_parts = []
    out: list[dict] = []
    assistants: list[tuple[int, dict]] = []  # (index in out, the original message)
    for m in messages:
        role = m.get("role")
        if role == "system":
            if not out:  # leading: the system prompt
                system_parts.append(str(m.get("content") or ""))
                continue
            _append(out, "user", [{"type": "text", "text": f"[note] {m.get('content') or ''}"}])
        elif role == "user":
            content = m.get("content")
            blocks = content if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]
            _append(out, "user", [b for b in blocks if b.get("type") != "text" or b.get("text")] or
                    [{"type": "text", "text": "(empty)"}])
        elif role == "assistant":
            blocks: list[dict] = []
            if str(m.get("content") or "").strip():
                blocks.append({"type": "text", "text": str(m["content"])})
            for call in m.get("tool_calls") or []:
                f = call.get("function") or {}
                try:
                    args = json.loads(f.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                blocks.append({"type": "tool_use", "id": _tool_id(call.get("id", "")),
                               "name": f.get("name", ""), "input": args if isinstance(args, dict) else {}})
            raw = _raw_content(m)
            if raw is not None and _same_reply(raw, blocks):
                blocks = raw  # as the API returned it, thinking in place (taken out again below)
            if not blocks:
                blocks = [{"type": "text", "text": "(no reply)"}]
            if not out:  # the Messages API starts with the user
                out.append({"role": "user", "content": [{"type": "text", "text": "(earlier conversation)"}]})
            assistants.append((len(out), m))
            out.append({"role": "assistant", "content": blocks})
        elif role == "tool":
            result = {"type": "tool_result", "tool_use_id": _tool_id(m.get("tool_call_id", "")),
                      "content": str(m.get("content") or "(no output)")}
            _append(out, "user", [result])
    _pair_tool_results(out)
    system = "\n\n".join(p for p in system_parts if p)
    head = {"system": system, "tools": [_tool(t) for t in tools or []]}
    fingerprints = [_fingerprint(head, out[:i]) for i, _ in assistants] + [_fingerprint(head, out)]
    _restore_thinking(out, assistants, fingerprints)
    return system, out, fingerprints


def _append(out: list[dict], role: str, blocks: list[dict]) -> None:
    """Consecutive messages of one role are one message; tool results come first in it."""
    if out and out[-1]["role"] == role:
        merged = out[-1]["content"] + blocks
        out[-1]["content"] = ([b for b in merged if b.get("type") == "tool_result"] +
                              [b for b in merged if b.get("type") != "tool_result"])
    else:
        out.append({"role": role, "content": list(blocks)})


def _pair_tool_results(out: list[dict]) -> None:
    """Every tool_use answered in the next message, and no result without its call: the API
    refuses either. (A trim can leave half of a pair; the harness keeps them together, but a
    conversation from another program may not.)"""
    for i, msg in enumerate(out):
        if msg["role"] != "assistant":
            continue
        ids = [b["id"] for b in msg["content"] if b.get("type") == "tool_use"]
        if not ids:
            continue
        nxt = out[i + 1] if i + 1 < len(out) and out[i + 1]["role"] == "user" else None
        if nxt is None:
            nxt = {"role": "user", "content": []}
            out.insert(i + 1, nxt)
        have = {b["tool_use_id"] for b in nxt["content"] if b.get("type") == "tool_result"}
        missing = [{"type": "tool_result", "tool_use_id": t, "content": "(no result was kept)"}
                   for t in ids if t not in have]
        nxt["content"] = missing + nxt["content"]
    for i, msg in enumerate(out):
        if msg["role"] != "user":
            continue
        prev = out[i - 1] if i > 0 and out[i - 1]["role"] == "assistant" else None
        called = {b["id"] for b in prev["content"] if b.get("type") == "tool_use"} if prev else set()
        kept = []
        for b in msg["content"]:
            if b.get("type") == "tool_result" and b["tool_use_id"] not in called:
                kept.append({"type": "text", "text": f"(an earlier tool result) {b['content']}"})
            else:
                kept.append(b)
        msg["content"] = ([b for b in kept if b.get("type") == "tool_result"] +
                          [b for b in kept if b.get("type") != "tool_result"]) or \
            [{"type": "text", "text": "(empty)"}]


def _fingerprint(head: dict, before: list[dict]) -> str:
    plain = [{"role": m["role"], "content": [b for b in m["content"]
                                             if b.get("type") not in ("thinking", "redacted_thinking")]}
             for m in before]
    blob = json.dumps([head, plain], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def _raw_content(message: dict) -> list[dict] | None:
    raw = ((message.get("_raw") or {}).get("anthropic") or {}).get("content")
    return [dict(b) for b in raw] if isinstance(raw, list) else None


def _same_reply(raw: list[dict], blocks: list[dict]) -> bool:
    """The stored reply says what the message says now (nothing rewrote its text or calls)."""
    text = "".join(b.get("text", "") for b in raw if b.get("type") == "text")
    calls = [(b.get("id"), b.get("name"), b.get("input")) for b in raw if b.get("type") == "tool_use"]
    mine_text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    mine_calls = [(b.get("id"), b.get("name"), b.get("input")) for b in blocks if b.get("type") == "tool_use"]
    return text.strip() == mine_text.strip() and calls == mine_calls


def _restore_thinking(out: list[dict], assistants: list[tuple[int, dict]], fingerprints: list[str]) -> None:
    """Keep thinking only in the newest assistant messages whose conversation is unchanged;
    take it out of the rest. (convert put every stored reply back whole, thinking included.)

    The API checks each thinking block against what came before it when it was made (the
    fingerprint stored with it), and each block sent, but the first, against the block sent just
    before it. So walking from the newest: a message keeps its thinking if its fingerprint
    matches, and if it is the thinking the newer kept one followed. The first that fails ends
    the run, and everything older goes out: the oldest may be left out, never one in between."""
    expected: str | None = "*"  # the newest kept may follow anything
    keeping = True
    for k in range(len(assistants) - 1, -1, -1):
        i, original = assistants[k]
        raw = (original.get("_raw") or {}).get("anthropic") or {}
        content = out[i]["content"]
        thinking = [b for b in content if b.get("type") in ("thinking", "redacted_thinking")]
        if not thinking:
            continue  # nothing to keep or lose; the run goes on past it
        ok = (keeping and raw.get("prefix") == fingerprints[k]
              and expected in ("*", _signature(thinking[-1])))
        if ok:
            expected = raw.get("after")
            keeping = expected is not None  # made after no thinking: none older may come before
        else:
            # Nothing newer kept yet: leaving out the newest is allowed, so an older one may still
            # be kept. Once one is kept, a failure is a gap: everything older goes.
            keeping = keeping and expected == "*"
            out[i]["content"] = [b for b in content
                                 if b.get("type") not in ("thinking", "redacted_thinking")] or \
                [{"type": "text", "text": "(no reply)"}]


def _has_thinking(converted: list[dict]) -> bool:
    return any(b.get("type") in ("thinking", "redacted_thinking")
               for m in converted for b in m["content"])


def _without_thinking(converted: list[dict]) -> list[dict]:
    return [{**m, "content": [b for b in m["content"]
                              if b.get("type") not in ("thinking", "redacted_thinking")]}
            for m in converted]


# ---------- ChatGPT plan (Sign in with ChatGPT) ----------
CHATGPT_URL = "https://api.openai.com/v1"
# fields the plan's Responses API refuses (developers.openai.com/siwc/.../preview-limitations)
CHATGPT_REFUSED = ("temperature", "top_p", "max_output_tokens", "previous_response_id", "metadata",
                   "user", "truncation", "background", "conversation")


class ChatGPTProvider(Provider):
    """A ChatGPT plan's models, signed in with chatgpt_auth: the Responses API, streamed and not
    stored (as the plan requires), the history sent whole each time like any other provider."""

    kind = "chatgpt"

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.url = (self.url or CHATGPT_URL).rstrip("/")

    @property
    def local(self) -> bool:
        return False

    def _auth(self, force: bool = False) -> dict:
        import chatgpt_auth

        try:
            return {"Authorization": f"Bearer {chatgpt_auth.token(force)}"}
        except chatgpt_auth.AuthError as exc:
            raise ProviderError(str(exc), None, not exc.signed_out, "auth") from None

    def _where(self) -> str:
        return self.name or "ChatGPT"

    def chat(self, messages, tools=None, temperature=None, max_tokens=4096) -> Reply:
        # temperature and max_tokens are not accepted by the plan's API: left out
        instructions, items = to_responses(messages)
        body: dict = {"model": self.model, "input": items, "store": False, "stream": True}
        if instructions:
            body["instructions"] = instructions
        if tools:
            body["tools"] = [{"type": "function", "name": t["function"]["name"],
                              "description": t["function"].get("description", ""),
                              "parameters": t["function"].get("parameters") or {"type": "object", "properties": {}}}
                             for t in tools]
        try:
            response = self._stream(f"{self.url}/responses", body, self._auth())
        except ProviderError as exc:
            if exc.status != 401:
                raise
            response = self._stream(f"{self.url}/responses", body, self._auth(force=True))
        return self._reply(response)

    def _stream(self, url: str, body: dict, headers: dict) -> dict:
        """POST, then read server-sent events until the response is complete. Only
        response.completed (or .incomplete) counts: an answer cut short is an error."""
        data = json.dumps(body).encode()
        for attempt in range(RETRIES + 1):
            request = urllib.request.Request(url, data=data, method="POST", headers={
                "Content-Type": "application/json", "Accept": "text/event-stream",
                "User-Agent": USER_AGENT, **self.headers, **headers})
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return self._events(response)
            except ProviderError as exc:  # said by the stream itself: a limit or a failure is final
                if exc.kind != "unreachable":
                    raise
                error, wait = exc, 1.0 * (attempt + 1)  # it was cut off: try once more
            except urllib.error.HTTPError as exc:
                error = self._http_error(exc)
                wait = _retry_after(exc.headers, attempt)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                error = ProviderError(f"{self._where()} unreachable: {getattr(exc, 'reason', exc)}",
                                      None, True, "unreachable")
                wait = 1.0 * (attempt + 1)
            if not error.retryable or attempt == RETRIES:
                raise error
            time.sleep(wait)
        raise AssertionError("unreachable")

    def _events(self, response) -> dict:
        lines: list[str] = []
        for raw in response:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line:
                if line.startswith("data:"):
                    lines.append(line[5:].lstrip())
                continue
            if not lines:
                continue
            payload, lines = "\n".join(lines), []
            if payload == "[DONE]":
                break
            try:
                event = json.loads(payload)
            except ValueError:
                continue
            kind = event.get("type", "")
            if kind in ("response.completed", "response.incomplete"):
                return event.get("response") or {}
            if kind in ("response.failed", "error"):
                err = (event.get("response") or {}).get("error") or event.get("error") or event
                code = str(err.get("code") or err.get("type") or "")
                message = str(err.get("message") or code or "the answer failed")
                if code in ("subscription_sharing_usage_limit_exceeded", "subscription_sharing_usage_unavailable"):
                    raise ProviderError(f"{self._where()}: the ChatGPT plan's usage limit is reached ({message})",
                                        429, False, "limit")
                raise ProviderError(f"{self._where()}: {message}", None,
                                    code in ("server_error", "rate_limit_exceeded"), "bad_request")
        raise ProviderError(f"{self._where()} ended the answer before it was complete", None, True,
                            "unreachable")

    def _reply(self, response: dict) -> Reply:
        text, reasoning, calls = [], [], []
        for item in response.get("output") or []:
            kind = item.get("type")
            if kind == "message":
                text += [c.get("text", "") for c in item.get("content") or [] if c.get("type") == "output_text"]
            elif kind == "function_call":
                calls.append(ToolCall(str(item.get("call_id") or item.get("id")), item["name"],
                                      item.get("arguments") or "{}"))
            elif kind == "reasoning":
                reasoning += [s.get("text", "") for s in item.get("summary") or []]
        usage = response.get("usage") or {}
        prompt = int(usage.get("input_tokens") or 0)
        cached = int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
        output = int(usage.get("output_tokens") or 0)
        self.usage.add(prompt, cached, output)
        finish = "tool_calls" if calls else "length" if response.get("status") == "incomplete" else "stop"
        content = "".join(text)
        if not content and not calls and response.get("status") == "incomplete":
            reason = (response.get("incomplete_details") or {}).get("reason") or "it stopped early"
            content = f"(the answer was cut short: {reason})"
        return Reply(content=content, reasoning="\n".join(r for r in reasoning if r), tool_calls=calls,
                     finish_reason=finish, prompt_tokens=prompt, completion_tokens=output)

    def context_size(self) -> int | None:
        if self.context:
            return self.context
        try:
            for m in self._listed():
                if m.get("slug") == self.model:
                    n = m.get("context_window") or m.get("context_length") or m.get("max_context_window")
                    return int(n) if n else None
        except (ProviderError, TypeError, ValueError):
            pass
        return None

    def _listed(self) -> list[dict]:
        body = self._request("GET", f"{self.url}/models", None, self._auth(), timeout=15, retries=0)
        listed = body.get("models") or body.get("data") or []
        return [m for m in listed if isinstance(m, dict) and m.get("visibility", "list") == "list"]

    def models(self) -> list[str]:
        return [str(m.get("slug") or m.get("id")) for m in self._listed()]


def to_responses(messages: list[dict]) -> tuple[str, list[dict]]:
    """Chat messages as Responses API input: leading system messages become `instructions` (the
    plan refuses system-role items), later ones developer messages; tool calls and their results
    become function_call and function_call_output items, each call answered exactly once."""
    instructions: list[str] = []
    items: list[dict] = []
    i = 0
    while i < len(messages) and messages[i].get("role") == "system":
        instructions.append(str(messages[i].get("content") or ""))
        i += 1
    called: set[str] = set()
    answered: set[str] = set()
    for m in messages[i:]:
        role, content = m.get("role"), m.get("content")
        text = content if isinstance(content, str) else json.dumps(content) if content else ""
        if role == "system":
            items.append({"role": "developer", "content": text})
        elif role == "user":
            items.append({"role": "user", "content": text})
        elif role == "assistant":
            if text:
                items.append({"role": "assistant", "content": text})
            for c in m.get("tool_calls") or []:
                call_id = str(c.get("id"))
                called.add(call_id)
                items.append({"type": "function_call", "call_id": call_id, "name": c["function"]["name"],
                              "arguments": c["function"].get("arguments") or "{}"})
        elif role == "tool":
            call_id = str(m.get("tool_call_id"))
            if call_id in called and call_id not in answered:
                answered.add(call_id)
                items.append({"type": "function_call_output", "call_id": call_id, "output": text})
            else:  # a result whose call was trimmed away: kept as words, not as a dangling item
                items.append({"role": "user", "content": f"[tool result]\n{text}"})
    # a call with no result (stopped mid-turn) would be refused: say it had none
    out: list[dict] = []
    for item in items:
        out.append(item)
        if item.get("type") == "function_call" and item["call_id"] not in answered:
            out.append({"type": "function_call_output", "call_id": item["call_id"], "output": "(no result)"})
            answered.add(item["call_id"])
    return "\n\n".join(x for x in instructions if x), out


# ---------- choosing one ----------
def make(spec: dict | None) -> Provider:
    """A provider from daexconfig.model_for(...) (kind, url, key, model, context, name...)."""
    if not spec:
        raise ProviderError("no model is set up: run `daex config` or the TUI's setup", None,
                            False, "config")
    common = dict(url=str(spec.get("url") or ""), model=str(spec.get("model") or ""),
                  key=spec.get("key"), name=str(spec.get("name") or ""),
                  context=int(spec.get("context") or 0), max_output=int(spec.get("maxOutput") or 0),
                  headers=dict(spec.get("headers") or {}), timeout=float(spec.get("timeout") or Provider.timeout))
    if spec.get("kind") == "anthropic":
        return AnthropicProvider(**common)
    if spec.get("kind") == "chatgpt":
        return ChatGPTProvider(**common)
    if spec.get("kind") in (None, "", "openai"):
        return OpenAIProvider(**common, send_reasoning=spec.get("sendReasoning"))
    raise ProviderError(f"unknown provider kind {spec.get('kind')!r}", None, False, "config")


def from_endpoint(url: str, model: str = "", key: str | None = None) -> OpenAIProvider:
    return OpenAIProvider(url=url, model=model, key=key, name="")
