"""Career Scout's work on the staff board (app/local/staff/source.py). Its routine is on the board anyway, as a routine whose owner it is. Here
is what is no time of the routine's rhythm: a look that the person asked for with words of their own, and a time in the shadow."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from app.local.ask.personal.store import Agents
from app.local.ask.scout import ID
from app.local.harness import states
from app.local.harness import tasks as t
from app.local.staff.states import CANCEL, ONE_OFF, VOX, Assignment, Event, History, Run


class Scouts:
    kind = "scout"

    def __init__(self, app) -> None:
        self._app = app

    async def assignments(self, since: datetime) -> Sequence[Assignment]:
        agent = await Agents.for_app(self._app).of_preset(ID)
        return [self._one(x, agent.id if agent else VOX) for x in await t.Tasks.for_app(self._app).lately(ID, 50) if (x.shadow or x.inputs.get("goal")) and (x.open or x.ended_at and x.ended_at > since)]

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
