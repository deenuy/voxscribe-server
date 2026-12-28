"""The only way work passes between roles (VOX-AGT-003). Pure.

A role names a receiver and a task, nothing else. Everything else on the record is the engine's: a
role that supplies any other field has its handoff refused, whatever the value.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields

from app.local.agents.records import Run
from app.local.agents.roles import Role

MAX_TASK_CHARS = 2_000

UNKNOWN_FIELD, MISSING_FIELD, BAD_FIELD = "unknown_field", "missing_field", "bad_field"
NOT_PERMITTED, CYCLE, TOO_DEEP, WRONG_PROVENANCE = "not_permitted", "cycle", "too_deep", "wrong_provenance"
APPROVAL_WAIVED = "approval_waived"


class HandoffRefused(Exception):
    """Carries a code, never the task."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Provenance:
    """Where the work came from, written by the engine from the run's own row."""

    tenant: str | None
    session_id: str | None
    turn_id: str | None
    origin: str

    @classmethod
    def of(cls, run: Run, tenant: str | None) -> Provenance:
        return cls(tenant, run.session_id, run.turn_id, run.origin_kind)


@dataclass(frozen=True)
class Handoff:
    run_id: str
    parent_step: int
    sender: str
    receiver: str
    task: str
    context: tuple[str, ...]        # references to context items; their text is fetched, not passed
    deadline: str                   # ISO 8601
    depth: int
    provenance: Provenance
    write_needs_approval: bool

    @classmethod
    def from_record(cls, record: Mapping) -> Handoff:
        names = {f.name for f in fields(cls)}
        if set(record) - names:
            raise HandoffRefused(UNKNOWN_FIELD)
        if names - set(record):
            raise HandoffRefused(MISSING_FIELD)
        made = cls(**record)
        if (not isinstance(made.task, str) or not 0 < len(made.task.strip()) <= MAX_TASK_CHARS
                or not isinstance(made.provenance, Provenance) or not isinstance(made.context, tuple)
                or not isinstance(made.depth, int) or not isinstance(made.parent_step, int)):
            raise HandoffRefused(BAD_FIELD)
        return made


def check(handoff: Handoff, *, roles: Mapping[str, Role], provenance: Provenance,
          path: tuple[str, ...], max_depth: int) -> None:
    """Raise HandoffRefused unless the sender may give this work. `path` is the roles that already
    hold the current task, the sender last."""
    if handoff.provenance != provenance:
        raise HandoffRefused(WRONG_PROVENANCE)
    if handoff.write_needs_approval is not True:
        raise HandoffRefused(APPROVAL_WAIVED)
    if handoff.receiver in path:
        raise HandoffRefused(CYCLE)
    sender = roles.get(handoff.sender)
    if sender is None or handoff.receiver not in sender.hands_to:
        raise HandoffRefused(NOT_PERMITTED)
    if handoff.depth != len(path) + 1 or handoff.depth > max_depth:
        raise HandoffRefused(TOO_DEEP)
