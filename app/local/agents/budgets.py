"""The limits of a run (VOX-AGT-004): the settings, the maximum each may be set to, and the one
question asked before every step. Pure.

The operator sets VOXSCRIBE_RUN_MAX_<NAME>. The token limit has no default: the operator chooses it,
and without it the engine runs nothing in the background and says why.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields

ENV_PREFIX = "VOXSCRIBE_RUN_MAX_"

# name -> the highest value the setting may have
MAXIMA = {
    "tokens": 200_000,
    "depth": 2,
    "handoffs": 12,
    "model_calls": 24,
    "tool_calls": 16,
    "seconds": 300,
    "scheduled_seconds": 600,
    "model_seconds": 120,
    "shown_tools": 12,
}


@dataclass(frozen=True)
class Limits:
    tokens: int
    depth: int = 2                  # the coordinator, and the role it hands to
    handoffs: int = 6
    model_calls: int = 12
    tool_calls: int = 8
    seconds: int = 120              # for a run a person started; waiting for a yes does not count
    scheduled_seconds: int = 300
    model_seconds: int = 60         # one model call
    shown_tools: int = 8            # in one step

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAXIMA[f.name]:
                raise ValueError(f"{ENV_PREFIX}{f.name.upper()}: must be a whole number from 1 to"
                                 f" {MAXIMA[f.name]}")

    @classmethod
    def from_settings(cls, values: Mapping[str, int]) -> Limits | None:
        """None when the operator set no token limit. Raises ValueError that names a bad setting."""
        if "tokens" not in values:
            cls(tokens=1, **values)         # the others are still checked
            return None
        return cls(**values)

    def run_seconds(self, origin: str) -> int:
        return self.scheduled_seconds if origin == "schedule" else self.seconds


@dataclass(frozen=True)
class Used:
    model_calls: int
    tool_calls: int
    handoffs: int
    tokens: int
    seconds: float


def limit_passed(limits: Limits, used: Used, step: str, *, origin: str, tokens: int = 0) -> str | None:
    """The limit that a next step of this kind (model_call, tool_call, handoff, or any other) would
    pass, or None. `tokens` is the most a model call can cost. That step is not started."""
    if used.seconds >= limits.run_seconds(origin):
        return "seconds"
    if step == "model_call":
        if used.model_calls >= limits.model_calls:
            return "model_calls"
        if used.tokens + tokens > limits.tokens:
            return "tokens"
    if step == "tool_call" and used.tool_calls >= limits.tool_calls:
        return "tool_calls"
    if step == "handoff" and used.handoffs >= limits.handoffs:
        return "handoffs"
    return None
