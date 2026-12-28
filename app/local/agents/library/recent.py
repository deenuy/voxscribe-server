"""What the last answer from the library was about, for the words that only make sense just after it: "who wrote
it", "show me more", "read that page" (VOX-TLS-016).

It holds titles and what was looked for, so it is in memory only: never in a row, a log or a trace. One entry per
conversation, for a few minutes and a few turns; whichever ends first. It goes when the person's data is erased and
when the device serves somebody else.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Any

from app.local import tenancy
from app.local.agents.library.titles import plain
from app.local.agents.library.words import Ask

KEEP_S = 300.0
KEEP_TURNS = 3                  # "what did you find?" is one of them
MAX_KEPT = 64


@dataclass(frozen=True)
class Recent:
    book: dict[str, Any] | None = None      # the one book it was about, when it was one
    page: int | None = None                 # the page that was cited or read last
    more: Ask | None = None                 # what "the next ones" asks for; None: that was all
    titles: frozenset[str] = field(default_factory=frozenset)      # named in it, so they need not be called a book
    at: float = 0.0
    turn: int = 0


_Key = tuple[str | None, str]
_kept: dict[_Key, Recent] = {}
_turns: dict[_Key, int] = {}            # the turn that asked the library last


def asked(session_id: str | None) -> None:
    """A turn of this conversation asks the library now."""
    if session_id is not None:
        _put(_turns, (tenancy.current_tenant(), session_id), _turn())


def keep(session_id: str | None, recent: Recent) -> None:
    if session_id is not None:
        key = (tenancy.current_tenant(), session_id)
        _put(_kept, key, replace(recent, at=time.monotonic(), turn=_turns.get(key, 0)))


def of(session_id: str | None, *, turn: int | None = None) -> Recent | None:
    key = (tenancy.current_tenant(), session_id or "")
    found = _kept.get(key)
    if found is None:
        return None
    if time.monotonic() - found.at > KEEP_S:
        del _kept[key]
        return None
    return found if turn is None or turn - found.turn <= KEEP_TURNS else None


def here() -> Recent | None:
    """For the conversation whose turn this is; None outside of one."""
    session = _session()
    return of(session.session_id, turn=session.usable_turns) if session is not None else None


def forget() -> None:
    """Everything of the tenant in scope."""
    tenant = tenancy.current_tenant()
    for kept in (_kept, _turns):
        for key in [k for k in kept if k[0] == tenant]:
            del kept[key]


def known(titles) -> frozenset[str]:
    return frozenset(plain(t) for t in titles)


def _put(where: dict, key: _Key, value) -> None:
    where.pop(key, None)
    where[key] = value
    while len(where) > MAX_KEPT:
        del where[next(iter(where))]


def _session():
    # Here, because the voice host is large and a run that nobody asked by voice needs nothing of it.
    from app.local.voice.host import current_session

    return current_session()


def _turn() -> int:
    session = _session()
    return session.usable_turns if session is not None else 0
