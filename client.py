"""Minimal client for a local OpenAI-compatible endpoint (the agent itself uses providers.py)."""

import providers
from harness import Reply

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
    """POST `messages` to <ENDPOINT>/chat/completions and return the reply (providers.py does
    the work; this keeps the experiments' old way of asking)."""
    provider = providers.from_endpoint(ENDPOINT, "" if model == MODEL else model)
    provider.timeout = timeout
    return provider.chat(messages, tools, temperature=temperature, max_tokens=max_tokens)


def context_size(endpoint: str | None = None, timeout: float = 5.0) -> int | None:
    """The context one request may use on a llama.cpp server (its per-slot n_ctx, from
    /props), or None when the server does not say."""
    return providers.from_endpoint(endpoint or ENDPOINT).context_size()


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
