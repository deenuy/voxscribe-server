"""What the board asks of whoever keeps work of its own.

A source is a small class over the tables that a feature has anyway. It projects them into states.Assignment and hands each action to
the control that the feature has anyway. It keeps nothing and decides nothing. To be on the board, a feature says so once, when the
engine starts:

    from app.local.staff import source, states

    class Scouts:
        kind = "scout"                                          # the first half of the id: "scout:<source_id>"

        async def assignments(self, since):                     # all that are open, and those that closed after `since`
            return [states.Assignment("scout", row.id, states.MISSION, row.title, states.WORKING, owner_id=row.agent_id,
                                      step=2, steps=5, expires_at=row.until, actions=(states.CANCEL,)) for row in ...]

        async def history(self, source_id):                     # for the drawer; None: there is no such work
            return states.History(runs=(...), events=(...))

        async def act(self, source_id, action, until=None):     # only an action that the assignment named, and only after states.check
            ...

    source.register(app, Scouts(app))

All three are called in the scope of the person. A source that raises costs its own rows and no other: the board says that it is
missing. States and actions are those of states.py. A step count, an end or a next time is given only when the feature really has one.
Whoever changes something publishes the event it has anyway; one that is not in chief.HEARD is told with chief.changed(app).
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from app.local.staff.states import Assignment, History


class Source(Protocol):
    kind: str

    async def assignments(self, since: datetime) -> Sequence[Assignment]: ...

    async def history(self, source_id: str) -> History | None: ...

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None: ...


def registered(app) -> dict[str, Source]:
    """kind -> the source, in the order in which they came."""
    found = getattr(app.state, "staff_sources", None)
    if found is None:
        found = app.state.staff_sources = {}
    return found


def register(app, source: Source) -> None:
    """Once for each engine. The same kind again takes the place of the one before."""
    if not source.kind.replace("_", "").isalnum():
        raise ValueError("the kind of a source is one word")
    registered(app)[source.kind] = source
