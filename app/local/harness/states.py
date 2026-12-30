"""How a piece of work of a specialist stands, in the words of the staff board. The one place where the two are compared."""
from __future__ import annotations

from app.local.harness import tasks as t
from app.local.staff import states as board

_CLOSED = {t.DONE: board.COMPLETED, t.FAILED: board.FAILED, t.CANCELLED: board.CANCELLED, t.WITHDRAWN: board.CANCELLED}
_OUTCOME = {t.OK: "ok", t.PARTIAL: "ok", t.EMPTY: "nothing_new", t.FAILED: "failed"}


def state_of(task: t.Task) -> str:
    if task.state == t.DONE and task.status == t.NEEDS_INPUT:
        return board.NEEDS_YOU
    if task.state in _CLOSED:
        return _CLOSED[task.state]
    if task.state == t.QUEUED:
        return board.RETRYING if task.error else board.QUEUED
    return board.WORKING


def outcome_of(task: t.Task) -> str:
    return "failed" if task.state == t.FAILED else _OUTCOME.get(task.status or "", "")
