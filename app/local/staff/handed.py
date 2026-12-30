"""What was handed over and has an end: long work with its pages, and background runs with the approvals they wait for.

Long work has no end of its own in its table. Its row in store.py holds it: two weeks from the day the chief first sees it, or as long as
the person gave it. Its choice waits for as long as lane.WAITS_FOR says, and longer when the person said so.
"""
from __future__ import annotations

from datetime import UTC, datetime

from app.local.agents import records as r
from app.local.agents.port import agent_runner, trace_run
from app.local.agents.roles import COORDINATOR, agent_roles
from app.local.agents.store import AgentStore
from app.local.ask.work import store as ws
from app.local.ask.work.lane import WAITS_FOR, Lane
from app.local.errors import ConflictError
from app.local.staff import states as st
from app.local.staff.states import Approval, Assignment, Event, History, Run
from app.local.staff.store import BY_PERSON, OVER, SETTLED, Rows

TITLE_CHARS = 90
_WORK = {ws.WAITING: st.QUEUED, ws.RUNNING: st.WORKING, ws.ASKING: st.NEEDS_YOU, ws.DONE: st.COMPLETED, ws.FAILED: st.FAILED, ws.STOPPED: st.CANCELLED}
_RUN = {r.QUEUED: st.QUEUED, r.RUNNING: st.WORKING, r.WAITING_APPROVAL: st.NEEDS_YOU, r.PAUSED: st.PAUSED, r.FINISHED: st.COMPLETED, r.DELIVERED: st.COMPLETED, r.FAILED: st.FAILED,
        r.CANCELLED: st.CANCELLED}
_OUTCOME = {st.COMPLETED: "ok", st.FAILED: "failed"}


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= TITLE_CHARS else f"{text[:TITLE_CHARS].rsplit(' ', 1)[0]} ..."


class LongWork:
    kind = "work"

    def __init__(self, app) -> None:
        self._app = app

    async def assignments(self, since: datetime) -> list[Assignment]:
        rows = await Rows.for_app(self._app).lately(since, self.kind)
        return [self._one(w, agent, rows.get(f"{self.kind}:{w.id}")) for w, agent in await ws.Store.for_app(self._app).lately(since)]

    def _one(self, w: ws.Work, agent: str | None, row: Assignment | None) -> Assignment:
        state, ends, ended = _WORK[w.state], row.expires_at if row is not None and row.open else None, w.ended_at or w.created_at
        if w.state == ws.ASKING:
            ends = max(w.ended_at + WAITS_FOR, ends or w.ended_at)
        elif state in st.OPEN:
            ends = ends or datetime.now(UTC) + st.MISSION_FOR
        else:                                   # its end came, or the person wanted no choice made: the row says which
            ends = None
            if row is not None and not row.open:
                state, ended = row.state, row.closed_at
        done = sum(1 for x in w.steps if x["state"] == "done")
        counted = w.state == ws.RUNNING and bool(w.steps)
        can = (st.CANCEL,) if state in st.OPEN else ()
        return Assignment(
            self.kind, w.id, st.MISSION, w.title, state, owner_id=agent or st.VOX, goal=w.request, doing=w.doing if w.state == ws.RUNNING else "", step=min(done + 1, len(w.steps)) if counted else None,
            steps=len(w.steps) if counted else None, wake_on="answer" if w.state == ws.ASKING else "", state_reason="your_choice" if w.state == ws.ASKING else "", expires_at=ends,
            created_at=w.created_at, updated_at=w.ended_at or w.started_at or w.created_at, closed_at=ended if state in st.CLOSED else None,
            last_outcome=_OUTCOME.get(state, ""), last_at=w.ended_at, opens=("thread", w.thread_id), actions=(st.EXTEND, *can) if can else (), trouble=state == st.FAILED)

    async def history(self, source_id: str) -> History | None:
        w = await ws.Store.for_app(self._app).get(source_id)
        if w is None:
            return None
        events = [Event(w.created_at, st.QUEUED, note="accepted")]
        if w.state == ws.ASKING:
            events.append(Event(w.ended_at, st.NEEDS_YOU, st.WORKING, "your_choice"))
        state = {ws.RUNNING: st.WORKING, ws.FAILED: st.FAILED, ws.STOPPED: st.CANCELLED}.get(w.state, st.COMPLETED)
        run = Run("1", state, w.started_at, w.ended_at, max(1, w.tries), "" if state == st.WORKING else _OUTCOME.get(state, state), "could_not_finish" if state == st.FAILED else "")
        return History((run,) if w.started_at is not None else (), tuple(reversed(events)))

    async def _of(self, source_id: str) -> Assignment | None:
        return next((a for a in await self.assignments(datetime.now(UTC)) if a.source_id == source_id), None)

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        now, a, lane = datetime.now(UTC), await self._of(source_id), Lane.of(self._app)
        if a is None:
            raise ConflictError("this work has ended")
        if action == st.EXTEND:
            return await Rows.for_app(self._app).lengthen(a, until, now)
        await self._end(lane, a, st.CANCELLED, BY_PERSON, now)

    async def _end(self, lane: Lane, a: Assignment, to: str, note: str, now: datetime) -> None:
        if a.state == st.NEEDS_YOU:
            await lane.leave(a.source_id)
        else:
            await lane.stop(a.source_id)
        await Rows.for_app(self._app).close(a, to, now, note)

    async def tend(self, now: datetime) -> int:
        """Each open one has an end, and what passed it stops. A row whose work has ended says so too, and goes when the person deleted the work."""
        rows, changed = Rows.for_app(self._app), 0
        found = {a.id: a for a in await self.assignments(now - st.MISSION_FOR)}
        kept = await rows.lately(now, self.kind)
        for a in found.values():
            if a.open and a.expires_at <= now:
                await self._end(Lane.of(self._app), a, st.EXPIRED, OVER, now)
                changed += 1
            elif a.open and a.state != st.NEEDS_YOU:
                changed += await rows.adopt(a, now)
        for id_, row in kept.items():
            if row.open and id_ not in found:
                await rows.forget(id_)
            elif row.open and not found[id_].open:
                await rows.move(id_, found[id_].state, now, SETTLED)
        return changed


class Handed:
    """A background run. The specialists behind Vox do its steps (agents/roles.py), so it is Vox's, and `doing` says who has it."""

    kind = "run"

    def __init__(self, app) -> None:
        self._app = app

    async def assignments(self, since: datetime) -> list[Assignment]:
        store, now = AgentStore.for_app(self._app), datetime.now(UTC)
        waiting: dict[str, list[Approval]] = {}
        for p in await store.proposals(state=r.WAITING):
            if p.expires_at > now:
                waiting.setdefault(p.run_id, []).append(Approval(p.id, p.read_back, p.args_digest, p.expires_at, p.side_effect, p.confirm, p.tainted))
        ended = [x for x in await store.runs(limit=30) if x.state not in r.OPEN_STATES and (x.finished_at or x.created_at) > since]
        return [self._one(x, tuple(waiting.get(x.id, ()))) for x in [*await store.open_runs(), *ended]]

    def _one(self, x: r.Run, approvals: tuple[Approval, ...]) -> Assignment:
        state, role = _RUN[x.state], agent_roles(self._app).get(x.current_agent or "")
        with_whom = "" if x.state != r.RUNNING or role is None else "Planning it" if role.name == COORDINATOR else f"With the {role.title.lower()}"
        return Assignment(
            self.kind, x.id, st.ONE_OFF, _short(x.request), st.NEEDS_YOU if approvals else state, goal=x.request, doing=with_whom, wake_on="approval" if approvals else "",
            state_reason="your_yes" if approvals else x.error_code or x.limit_hit or "", created_at=x.created_at, updated_at=x.finished_at or x.started_at or x.created_at,
            closed_at=(x.finished_at or x.created_at) if state in st.CLOSED else None, last_outcome=_OUTCOME.get(state, ""), last_at=x.finished_at, opens=("run", x.id),
            actions=(st.CANCEL,) if x.state in r.OPEN_STATES else (), approvals=approvals, trouble=state == st.FAILED)

    async def history(self, source_id: str) -> History | None:
        store = AgentStore.for_app(self._app)
        x = await store.run(source_id)
        if x is None:
            return None
        events = [Event(x.created_at, st.QUEUED, note="accepted")]
        for e in await store.journal(x.id):
            if e.step.kind in (r.PROPOSAL, r.DECISION):
                events.append(Event(e.at, st.NEEDS_YOU if e.step.kind == r.PROPOSAL else st.WORKING, note="your_yes" if e.step.kind == r.PROPOSAL else e.step.outcome or "decided"))
        state = _RUN[x.state]
        run = Run("1", state if state in st.CLOSED else st.WORKING, x.started_at, x.finished_at, 1, _OUTCOME.get(state, state if state in st.CLOSED else ""), x.error_code or "")
        return History((run,) if x.started_at is not None else (), tuple(reversed(events)))

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        try:
            run = await AgentStore.for_app(self._app).move_run(source_id, r.CANCELLED)
        except r.NotAllowed:
            raise ConflictError("the run has already ended") from None
        if run is not None:
            trace_run(self._app, run)
            agent_runner(self._app).notify(run.id)


def sources(app) -> list:
    return [LongWork(app), Handed(app)]
