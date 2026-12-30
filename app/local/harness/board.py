"""A specialist's work on the staff board (app/local/staff/source.py). A routine that it looks after is on the board anyway, as a routine whose
owner it is. Here is what is no time of the routine's rhythm: a look that the person asked for with words of their own, and a time in the shadow."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime

from app.local.harness import states
from app.local.harness import tasks as t
from app.local.staff import source
from app.local.staff.states import CANCEL, ONE_OFF, VOX, Assignment, Event, History, Run


def register(app, kind: str, agent: str, owner: Callable[[], Awaitable[str | None]]) -> None:
    """`agent`: the specialist's id in its file. `owner`: the id of the person's agent that it is."""
    source.register(app, Work(app, kind, agent, owner))


def changed(app) -> None:
    """The board is another one now. Nothing without a board."""
    # lazy: the chief reads routines, and a routine may be a specialist's
    from app.local.staff import chief

    chief.changed(app)


class Work:
    def __init__(self, app, kind: str, agent: str, owner: Callable[[], Awaitable[str | None]]) -> None:
        self._app, self.kind, self._agent, self._owner = app, kind, agent, owner

    async def assignments(self, since: datetime) -> Sequence[Assignment]:
        owner = await self._owner() or VOX
        return [self._one(x, owner) for x in await t.Tasks.for_app(self._app).lately(self._agent, 50) if (x.shadow or x.inputs.get("goal")) and (x.open or x.ended_at and x.ended_at > since)]

    def _one(self, x: t.Task, owner: str) -> Assignment:
        routine = x.reply_to.get("routine")
        return Assignment(self.kind, x.id, ONE_OFF, x.goal if not x.shadow else f"A trial of {x.goal}", states.state_of(x), owner_id=owner, state_reason=x.error or "", doing=x.step if x.state == t.WORKING else "",
                          step=x.progress.get("at") if x.state == t.WORKING else None, steps=x.progress.get("of") if x.state == t.WORKING else None, created_by="engine" if x.shadow else "person", created_at=x.created_at,
                          updated_at=x.ended_at or x.started_at or x.created_at, closed_at=x.ended_at, parent_id=f"routine:{routine}" if routine else None, last_outcome=states.outcome_of(x), last_at=x.ended_at,
                          actions=(CANCEL,) if x.open else (), opens=("routine", routine) if routine else None, trouble=x.state == t.FAILED)

    async def history(self, source_id: str) -> History | None:
        x = await t.Tasks.for_app(self._app).get(source_id)
        if x is None:
            return None
        n = len((x.result or {}).get("items", ()))
        run = Run(x.id, states.state_of(x), x.started_at, x.ended_at, max(1, x.attempts), states.outcome_of(x), x.error or "", f"{n} found" if x.result else "")
        return History((run,) if x.started_at else (), tuple(Event(at, to) for at, to in ((x.ended_at, states.state_of(x)), (x.started_at, "working"), (x.created_at, "queued")) if at is not None))

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        if action == CANCEL:
            await t.Tasks.for_app(self._app).cancel(source_id)
