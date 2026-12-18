"""How much a chat's agents may use before the user is asked (ADR-0002, section 6).

A budget is a line of limits, as it stands in the config (workers.budget) or after /budget:

    "2h"    "20 turns"    "500k tokens"    "$5"    "2h, 500k tokens"    "" or "off": none

Turns and time can be counted for every agent. Tokens and cost only for those that report them, so
a limit in those alone does not hold the others: `unknown` says whom.
"""

import re

KINDS = ("turns", "seconds", "tokens", "cost")
_UNITS = {"h": ("seconds", 3600), "hour": ("seconds", 3600), "hours": ("seconds", 3600),
          "m": ("seconds", 60), "min": ("seconds", 60), "minute": ("seconds", 60), "minutes": ("seconds", 60),
          "turn": ("turns", 1), "turns": ("turns", 1), "token": ("tokens", 1), "tokens": ("tokens", 1),
          "ktokens": ("tokens", 1e3), "mtokens": ("tokens", 1e6)}
WARN = 0.8  # of a limit: the user sees it coming


def parse(text: str) -> dict[str, float]:
    """The limits a line names. Raises ValueError, in words, for what it cannot read."""
    out: dict[str, float] = {}
    for part in re.split(r"\s*(?:,(?!\d)|\band\b|\+)\s*", text.strip().lower()):
        if part in ("", "off", "none", "0"):
            continue
        money = re.fullmatch(r"\$\s*(\d+(?:\.\d+)?)", part)
        other = re.fullmatch(r"(\d[\d,]*(?:\.\d+)?)\s*([km]?)\s*([a-z]*)", part)
        if money:
            kind, amount = "cost", float(money[1])
        elif other:
            number, scale, unit = float(other[1].replace(",", "")), other[2], other[3]
            if scale and unit not in ("token", "tokens"):  # "30m", "30min": not millions
                unit, scale = scale + unit, ""
            if unit not in _UNITS:
                raise ValueError(f"{part} has no unit: 2h, 30m, 20 turns, 500k tokens or $5")
            kind, size = _UNITS[unit]
            amount = number * size * {"k": 1e3, "m": 1e6}.get(scale, 1)
        else:
            raise ValueError(f"{part} is not a limit: 2h, 30m, 20 turns, 500k tokens or $5")
        if amount <= 0:
            raise ValueError(f"{part} leaves nothing: use off for no limit")
        out[kind] = amount
    return out


def add(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) + b.get(k, 0) for k in KINDS if a.get(k) or b.get(k)}


def over(used: dict, limit: dict, share: float = 1.0) -> list[str]:
    """The kinds whose limit (or that share of it) is reached."""
    return [k for k in KINDS if limit.get(k) and used.get(k, 0) >= limit[k] * share]


def amount(kind: str, n: float) -> str:
    if kind == "seconds":
        minutes = round(n / 60)
        return f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 and minutes % 60 else f"{minutes // 60}h" if minutes >= 60 else f"{minutes}m"
    if kind == "cost":
        return f"${n:.2f}"
    if kind == "tokens":
        return f"{n / 1e6:.1f}M tokens" if n >= 1e6 else f"{n / 1e3:.0f}k tokens" if n >= 1e4 else f"{n:.0f} tokens"
    return f"{n:.0f} turn{'' if round(n) == 1 else 's'}"


def words(of: dict) -> str:
    return ", ".join(amount(k, of[k]) for k in KINDS if of.get(k)) or "nothing"


def against(used: dict, limit: dict) -> str:
    """Each limit with what went towards it."""
    return ", ".join(f"{amount(k, used.get(k, 0))} of {amount(k, limit[k])}" for k in KINDS if limit.get(k))
