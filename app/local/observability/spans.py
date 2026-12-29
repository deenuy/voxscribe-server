"""One span, and what it may carry (VOX-OBS-002). Pure.

Everything is dropped unless it is named here. An attribute has a kind, and a value that is not of
that kind is dropped too, so a text put by mistake where a code belongs does not get through: a code
is one lower-case word, an identifier is a UUID, a count is a whole number.
"""
from __future__ import annotations

import re
import secrets
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

TURN, RUN, JOB, EVALUATION = "turn", "run", "job", "evaluation"
STEP, CONNECTOR, MEMORY = "step", "connector", "memory"     # a tool graph's step, a tool server, a look into memory
KINDS = frozenset({TURN, RUN, JOB, EVALUATION, STEP, CONNECTOR, MEMORY, "heard", "route", "model_call", "tool_call", "gate", "first_sentence",
                   "first_audio", "pause", "written", "wait", "interruption", "draft",
                   "network", "voice", "stop", "turn_hint", "handoff", "proposal", "review", "delivery"})
AGENTS = frozenset({"coordinator", "researcher", "bookhound", "writer", "reviewer", "unknown"})

_CODE = re.compile(r"[a-z][a-z0-9_.]{0,63}")
_TOOL = re.compile(r"[a-z][a-z0-9_]{0,31}(?:\.[a-z][a-z0-9_]{0,31}){1,3}")
_MODEL = re.compile(r"(?!sk-|pk-)[a-z0-9][A-Za-z0-9._/-]{0,79}(?::[A-Za-z0-9._-]{1,40})?")
_VERSION = re.compile(r"(?=[A-Za-z0-9._@+-]*\d)[A-Za-z0-9._@+-]{1,64}")
_MAX_COUNT = 2**31 - 1


def code(value: Any) -> str | None:
    """A code, without what follows its first colon: that part can name something a model wrote."""
    word = value.partition(":")[0] if isinstance(value, str) else ""
    return word if _CODE.fullmatch(word) else None


def _matching(shape: re.Pattern[str]) -> Callable[[Any], str | None]:
    return lambda value: value if isinstance(value, str) and shape.fullmatch(value) else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX_COUNT else None


def _flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _id(value: Any) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


def is_id(value: Any) -> bool:
    return _id(value) is not None


def _agent(value: Any) -> str | None:
    return value if isinstance(value, str) and value in AGENTS else None


def _tool(value: Any) -> str | None:
    return value if value == "unknown" else _matching(_TOOL)(value)


_model, _version = _matching(_MODEL), _matching(_VERSION)

ATTRIBUTES: Mapping[str, Callable[[Any], Any]] = {
    # what joins a span to the engine's own records. A gate record is found by its turn and step
    "session": _id, "turn": _id, "run": _id, "tool_row": _id, "proposal": _id, "step": _count,
    "mode": code, "policy_version": _version, "origin": code,
    # who and what
    "agent": _agent, "sender": _agent, "receiver": _agent, "tool": _tool, "route": code, "model": _model, "connector": code,
    "instructions_version": _version, "early": _flag, "of": code,
    # what came of it
    "error_code": code, "decision": code, "category": code, "ended": code,
    # how much
    "chars": _count, "words": _count, "sentences": _count, "clauses": _count, "tokens_in": _count,
    "tokens_out": _count, "tokens": _count, "estimated": _flag, "model_calls": _count, "tool_calls": _count, "handoffs": _count,
    "tries": _count, "found": _count, "items": _count, "first_token_ms": _count, "load_ms": _count, "cost_us": _count,
    # a conversation: where its sound came from, and what the audio model said of its pauses (voice/turn_hint.py)
    "sound": code, "pauses": _count, "went_on": _count, "sooner": _count, "wrong": _count, "held": _count,
    # an evaluation, whose cases are made up
    "dataset": code, "cases": _count, "passed": _count, "failed": _count,
}


def kept(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """The attributes that are on the list and are what they should be."""
    out = {}
    for name, value in attributes.items():
        check = ATTRIBUTES.get(name)
        if check is not None and (value := check(value)) is not None:
            out[name] = value
    return out


def trace_id(of: str) -> str:
    """The trace of a turn or a run is found by its identifier: the same 32 digits, without the dashes."""
    return uuid.UUID(of).hex


def root_id(trace: str) -> str:
    return trace[:16]


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    name: str
    kind: str
    started_at: datetime
    duration_ms: int
    status: str
    tenant: str | None = None
    parent_span_id: str | None = None
    run_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)


def make(*, trace: str, kind: str, started_at: datetime, duration_ms: int, status: str, tenant: str | None,
         name: str | None = None, root: bool = False, run_id: str | None = None,
         attributes: Mapping[str, Any] | None = None) -> Span:
    """A span with everything that is not allowed taken out. ValueError for one that must not exist."""
    if kind not in KINDS:
        raise ValueError("not a kind of span")
    if kind == EVALUATION and tenant is not None:
        raise ValueError("an evaluation carries no person's key")
    return Span(trace_id=trace, span_id=root_id(trace) if root else secrets.token_hex(8),
                parent_span_id=None if root else root_id(trace), name=code(name) or kind, kind=kind,
                started_at=started_at, duration_ms=max(0, min(int(duration_ms), _MAX_COUNT)),
                status=code(status) or "unknown", tenant=tenant, run_id=run_id, attributes=kept(attributes or {}))
