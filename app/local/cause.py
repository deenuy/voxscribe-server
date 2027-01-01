"""What the work that runs now was done for: a spoken turn, a question, a routine, a run, a message to the phone.

    current()                   the cause of what runs now
    of_turn(turn, session)      a spoken turn began: its cause from here on, also for the background work that it starts
    because(kind, ref)          the same for a block. A turn that is under way stays named: a question asked by a turn has both

It travels with the task, as the trace does (observability/trace.py sets it), and is there without traces as well. Identifiers only. Two
records read it: what left this machine (egress/) and what changed in the memory.
"""
from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator
from dataclasses import dataclass, replace

TURN, ASK, RUN, ROUTINE, WATCH, NOTICE, FEED = "turn", "ask", "run", "routine", "watch", "notice", "feed"


@dataclass(frozen=True)
class Cause:
    kind: str = ""                  # empty: nothing was said about it. The engine did it by itself, or for a page that was opened
    ref: str | None = None
    session: str | None = None      # the spoken conversation (meetings.id)
    turn: str | None = None         # the spoken turn (turns.id)


NOTHING = Cause()
_current: contextvars.ContextVar[Cause | None] = contextvars.ContextVar("voxscribe_cause", default=None)


def current() -> Cause:
    return _current.get() or NOTHING


def turn_of() -> str | None:
    """The spoken turn or the question behind what runs now, as memory and the tools name a turn."""
    now = current()
    return now.turn or (now.ref if now.kind == ASK else None)


def of_turn(turn: str, session: str) -> None:
    _current.set(Cause(TURN, turn, session, turn))


@contextlib.contextmanager
def because(kind: str, ref: str | None = None, *, session: str | None = None, turn: str | None = None) -> Iterator[None]:
    known = current()
    token = _current.set(replace(known, kind=kind, ref=ref, session=session or known.session, turn=turn or known.turn))
    try:
        yield
    finally:
        _current.reset(token)
