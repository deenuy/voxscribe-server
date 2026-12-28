"""What a role's model said in one step: an answer, one tool call, or one handoff (VOX-AGT-005). Pure.

    {"tool": "books.find", "args": {"query": "tides"}}
    {"hand_to": "bookhound", "task": "..."}
    {"answer": "..."}, or any other text, is the answer

Nothing is repaired. A step with a malformed object, an extra field or two objects asks for nothing.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

MALFORMED, NOT_ONE = "malformed_json", "more_than_one_object"
MAX_ANSWER_CHARS = 4_000

_THINKING = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"^```[a-z]*\s*|\s*```$", re.IGNORECASE)
_ASKS = re.compile(r"\"(?:tool|hand_to)\"")


@dataclass(frozen=True)
class Answer:
    text: str


@dataclass(frozen=True)
class ToolRequest:
    tool: str
    args: Any


@dataclass(frozen=True)
class HandoffRequest:
    to: str
    fields: dict = field(default_factory=dict)      # as the model wrote them, checked by the engine


@dataclass(frozen=True)
class Invalid:
    code: str


def read(text: str) -> Answer | ToolRequest | HandoffRequest | Invalid:
    said = _FENCE.sub("", _THINKING.sub("", text or "").strip()).strip()
    asks = len(_ASKS.findall(said))
    if not asks:
        if not said.startswith("{"):
            return Answer(said[:MAX_ANSWER_CHARS])
        try:
            found = json.loads(said)
        except (ValueError, RecursionError):
            return Invalid(MALFORMED)
        whole = set(found) == {"answer"} and isinstance(found["answer"], str)
        return Answer(found["answer"].strip()[:MAX_ANSWER_CHARS]) if whole else Invalid(MALFORMED)
    if asks > 1:
        return Invalid(NOT_ONE)
    try:
        found, _ = json.JSONDecoder().raw_decode(said, said.index("{"))
    except ValueError:                  # no brace at all, or not JSON; RecursionError is one too deep
        return Invalid(MALFORMED)
    except RecursionError:
        return Invalid(MALFORMED)
    if isinstance(found.get("tool"), str) and set(found) == {"tool", "args"}:
        return ToolRequest(found["tool"], found["args"])
    if isinstance(found.get("hand_to"), str):
        return HandoffRequest(found["hand_to"], {k: v for k, v in found.items() if k != "hand_to"})
    return Invalid(MALFORMED)
