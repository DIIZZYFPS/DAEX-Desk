"""Minimal client for a local OpenAI-compatible endpoint."""

import json
import urllib.error
import urllib.request

from harness import Reply, ToolCall

ENDPOINT = "http://127.0.0.1:8080/v1"
MODEL = "local-model"
SYSTEM_PROMPT = "You are a concise assistant."


def build_prompt(
    user_input: str, history: list[dict] | None = None, system: str = SYSTEM_PROMPT
) -> list[dict]:
    """Assemble an OpenAI-compatible chat message list."""
    messages = [{"role": "system", "content": system}]
    messages.extend(history or [])
    messages.append({"role": "user", "content": user_input})
    return messages


def send_prompt(
    messages: list[dict],
    model: str = MODEL,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    timeout: float = 300.0,
    tools: list[dict] | None = None,
) -> Reply:
    """POST `messages` to <ENDPOINT>/chat/completions and return the reply."""
    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools:
        body["tools"] = tools
    payload = json.dumps(body).encode()

    request = urllib.request.Request(
        f"{ENDPOINT}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise ConnectionError(f"{ENDPOINT} returned {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ConnectionError(f"{ENDPOINT} unreachable: {exc}") from exc

    choice = body["choices"][0]
    timings = body.get("timings") or {}  # llama.cpp: what was recomputed, and how fast
    message = choice["message"]
    return Reply(
        content=message.get("content") or "",
        reasoning=message.get("reasoning_content") or "",
        tool_calls=[
            ToolCall(call["id"], call["function"]["name"], call["function"]["arguments"])
            for call in message.get("tool_calls") or []
        ],
        finish_reason=choice["finish_reason"],
        prompt_tokens=body["usage"]["prompt_tokens"],
        completion_tokens=body["usage"]["completion_tokens"],
        recomputed=int(timings.get("prompt_n") or 0),
        prefill_ms=float(timings.get("prompt_ms") or 0.0),
    )


def context_size(endpoint: str | None = None, timeout: float = 5.0) -> int | None:
    """The context one request may use on a llama.cpp server (its per-slot n_ctx, from
    /props), or None when the server does not say."""
    base = (endpoint or ENDPOINT).rstrip("/").removesuffix("/v1")
    try:
        with urllib.request.urlopen(f"{base}/props", timeout=timeout) as response:
            props = json.load(response)
        n_ctx = int(props["default_generation_settings"]["n_ctx"])
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        return None
    return n_ctx if n_ctx > 0 else None


def chat_loop(first_message: str, turns: int = 3) -> list[dict]:
    """Run up to `turns` exchanges, carrying history between calls."""
    history: list[dict] = []

    for turn in range(turns):
        user_input = first_message if turn == 0 else input("you> ")
        if not user_input.strip():
            break

        try:
            reply = send_prompt(build_prompt(user_input, history)).content
        except (ConnectionError, KeyError, ValueError) as exc:
            print(f"[error] {exc}")
            break

        print(f"bot> {reply}")
        history += [
            {"role": "user", "content": user_input},
            {"role": "assistant", "content": reply},
        ]

    return history


if __name__ == "__main__":
    chat_loop("hello", turns=3)
