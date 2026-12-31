"""What the person set and Vox goes on with: routines, watches, the brief, the look ahead in the calendar and check-ins, as sources of the
board. Each reads the tables that it has anyway and hands an action to the control that it has anyway."""
from __future__ import annotations

from datetime import datetime, timedelta

from app.local.ask.routines import research
from app.local.ask.routines import service as routines
from app.local.ask.routines import store as rs
from app.local.checkins import schedule as checkins
from app.local.checkins.store import Checkins
from app.local.chief_of_staff import sources as brief_sources
from app.local.chief_of_staff.brief import now_and_zone
from app.local.chief_of_staff.schedule import BriefSchedule
from app.local.chief_of_staff.store import ChiefStore
from app.local.errors import ConflictError, NotFoundError
from app.local.occasions.look import EVERY, LookAhead
from app.local.occasions.store import OccasionStore
from app.local.responsibilities import lines
from app.local.responsibilities import look as watching
from app.local.responsibilities import service as watches
from app.local.responsibilities import store as ws
from app.local.staff import states as st
from app.local.staff.states import Assignment, Event, History, Run

OVERDUE = timedelta(minutes=10)         # a time that passed by more, with nothing begun, is not kept
OK, NOTHING_NEW, FAILED, NETWORK_OFF = "ok", "nothing_new", "failed", "network_off"
RUNS = 20


def _outcome(x: dict) -> str:
    return OK if x["outcome"] == rs.NEW else x["outcome"]


class Routines:
    kind = "routine"

    def __init__(self, app) -> None:
        self._app = app

    def _works(self, r: rs.Routine, last: dict | None, now: datetime) -> bool:
        if r.kind == rs.RESEARCH:
            return routines.working(self._app, r.id)
        return last is not None and last["ended_at"] is None and now - last["started_at"] < routines.LEASE

    async def assignments(self, since: datetime) -> list[Assignment]:
        store, now = rs.Store.for_app(self._app), routines.now_of(self._app)
        return [self._one(r, await store.history(r.id), now) for r in await store.all()]

    def _one(self, r: rs.Routine, runs: list[dict], now: datetime) -> Assignment:
        done = next((x for x in runs if x["outcome"]), None)
        works, paused = self._works(r, runs[0] if runs else None, now), r.state == rs.PAUSED
        again = not works and not paused and bool(runs) and runs[0]["ended_at"] is None      # cut off, or it did not work: the same time comes once more
        overdue = not works and not paused and r.next_at is not None and now - r.next_at > OVERDUE
        failed = done is not None and done["outcome"] == rs.FAILED
        can = [] if works or r.kind != rs.RESEARCH or not research.on(self._app) else [st.RUN_NOW]
        return Assignment(
            self.kind, r.id, st.SCHEDULED, r.title, st.WORKING if works else st.PAUSED if paused else st.RETRYING if again else st.SLEEPING, owner_id=r.agent_id or st.VOX, goal=r.task,
            state_reason="overdue" if overdue else "last_failed" if failed and not works else "", wake_at=None if paused else r.next_at, created_at=r.created_at,
            updated_at=(runs[0]["ended_at"] or runs[0]["started_at"]) if runs else r.created_at, last_outcome=_outcome(done) if done else "", last_at=done["ended_at"] if done else None,
            actions=(st.RESUME if paused else st.PAUSE, *can, st.CANCEL), opens=("routine", r.id), trouble=overdue or again or failed and not works)

    async def history(self, source_id: str) -> History | None:
        store = rs.Store.for_app(self._app)
        r = await store.get(source_id)
        if r is None:
            return None
        found = []
        for x in (await store.history(r.id))[:RUNS]:
            ended = x["ended_at"] is not None
            state = (st.FAILED if x["outcome"] in (rs.FAILED, rs.NETWORK_OFF) else st.COMPLETED) if ended else st.WORKING if self._works(r, x, routines.now_of(self._app)) else st.RETRYING
            found.append(Run(str(x["number"]), state, x["started_at"], x["ended_at"], max(1, x["attempts"]), _outcome(x) if x["outcome"] else "", x["error"] or "", f"{x['shown']} new" if x["shown"] else ""))
        return History(tuple(found), (Event(r.created_at, st.SLEEPING, note="accepted"),))

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        if action == st.RUN_NOW:
            await routines.research_now(self._app, source_id)
        elif action == st.CANCEL:
            await routines.remove(self._app, source_id)
        elif (done := await routines.change(self._app, source_id, active=action == st.RESUME)) == routines.FULL:
            raise ConflictError(f"at most {rs.MOST} routines can be active")
        elif done is None:
            raise NotFoundError("there is no routine with that id")


_WATCH = {ws.ACTIVE: st.WATCHING, ws.PAUSED: st.PAUSED, ws.FAILING: st.RETRYING, ws.CANCELLED: st.CANCELLED}


class Watches:
    kind = "watch"

    def __init__(self, app) -> None:
        self._app = app

    @staticmethod
    def _state(state: str, ended_by: str | None) -> str:
        return _WATCH.get(state) or (st.EXPIRED if ended_by == ws.BY_DATE else st.COMPLETED)

    async def assignments(self, since: datetime) -> list[Assignment]:
        store, now = ws.Store.for_app(self._app), watching.now_of(self._app)
        held, found = await watches.timing(self._app).held(), []
        for w in [*await store.live(), *await store.ended(since)]:
            looks, state = await store.looks(w.id), self._state(w.state, w.ended_by)
            if state == st.WATCHING and w.id in held:
                state = st.WORKING
            found.append(Assignment(
                self.kind, w.id, st.WATCH, lines.capital(lines.topic(w)), state, goal=w.words, state_reason="no_source" if w.state == ws.FAILING else "", wake_on="news",
                wake_at=w.next_look_at if w.state in ws.LOOKED_AFTER else None, expires_at=w.until_at or now + st.WATCH_FOR, done_when="confirmed", created_at=w.created_at, closed_at=w.ended_at,
                last_outcome=OK if looks.done else "", last_at=looks.last_at, opens=("watch", w.id), trouble=w.state == ws.FAILING,
                actions=() if not w.live else (st.RESUME if w.state == ws.PAUSED else st.PAUSE, st.EXTEND, st.CANCEL)))
        return found

    async def history(self, source_id: str) -> History | None:
        store = ws.Store.for_app(self._app)
        w = await store.get(source_id)
        if w is None:
            return None
        events, before = [], ""
        for state, by, reason, at in await store.changes(w.id):
            to = self._state(state, ws.BY_DATE if reason == ws.BY_DATE else ws.BY_EVENT)
            events.append(Event(at, to, before, reason or ("accepted" if not before else "by_person" if by == ws.PERSON else "")))
            before = to
        runs = tuple(Run(str(x["number"]), st.COMPLETED if x["outcome"] == ws.LOOKED else st.FAILED, x["started_at"], x["ended_at"], 1, OK if x["outcome"] == ws.LOOKED else x["outcome"],
                         "" if x["outcome"] == ws.LOOKED else x["outcome"], f"{x['found']} found" if x["found"] else "") for x in await store.last_looks(w.id, RUNS))
        return History(runs, tuple(reversed(events)))

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        if action == st.EXTEND:
            await watches.until(self._app, source_id, until)
        elif action == st.RESUME:
            await watches.again(self._app, source_id)
        else:
            await watches.stop(self._app, source_id, pause=action == st.PAUSE)

    async def tend(self, now: datetime) -> int:
        """A watch without an end, from before there was a board, gets one. One whose day came while it was paused ends, and the person is told as for every other."""
        done = 0
        for w in await ws.Store.for_app(self._app).live():
            if w.until_at is None:
                await watches.until(self._app, w.id, now + st.WATCH_FOR)
                done += 1
            elif w.until_at <= now and await watching.over(self._app, w.id):
                await watches.timing(self._app).drop(w.id)
                done += 1
        return done


class Brief:
    """Once a day at its time, when the person turned it on."""

    kind = "brief"

    def __init__(self, app) -> None:
        self._app = app

    async def assignments(self, since: datetime) -> list[Assignment]:
        store = ChiefStore.for_app(self._app)
        settings = await store.settings()
        if not settings.enabled and settings.last_day is None:      # it was never on: nobody asked for it
            return []
        made = await store.scheduled(1)
        at = await BriefSchedule(self._app, missed_window=timedelta(hours=12)).next_at() if settings.enabled else None
        return [Assignment(self.kind, "day", st.SCHEDULED, "Morning brief", st.SLEEPING if settings.enabled else st.PAUSED, goal="What matters today, from your calendar, reminders and mail.",
                           wake_at=at, last_outcome=OK if made else "", last_at=made[0].made_at if made else None, opens=("brief", "day"), actions=(st.PAUSE if settings.enabled else st.RESUME,))]

    async def history(self, source_id: str) -> History | None:
        return History(tuple(Run(str(b.id), st.COMPLETED, b.made_at, b.made_at, outcome=OK) for b in await ChiefStore.for_app(self._app).scheduled(RUNS))) if source_id == "day" else None

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        store = ChiefStore.for_app(self._app)
        s, (now, tz) = await store.settings(), now_and_zone(self._app)
        await store.save_settings(enabled=action == st.RESUME, brief_time=s.brief_time, place=s.place, local_now=now.astimezone(tz))
        self._app.state.due_scheduler.notify()


class Calendar:
    """The look ahead, every five minutes while the calendar can be read and the person wants to be told."""

    kind = "calendar"

    def __init__(self, app) -> None:
        self._app = app

    async def assignments(self, since: datetime) -> list[Assignment]:
        seen = LookAhead.of(self._app).seen
        if (await OccasionStore.for_app(self._app).settings()).off or seen.state not in (brief_sources.OK, brief_sources.FAILED):
            return []                   # switched off, or no calendar is connected
        failed = seen.state == brief_sources.FAILED
        return [Assignment(self.kind, "ahead", st.STANDING, "Calendar lookout", st.RETRYING if failed else st.WATCHING, goal="Looks ahead in your calendar and tells you in time what is coming.", wake_on="calendar",
                           wake_at=seen.tried_at + EVERY if seen.tried_at else None, state_reason="calendar_not_read" if failed else "", created_by="engine", last_outcome=OK if seen.good_at else "",
                           last_at=seen.good_at, trouble=failed)]

    async def history(self, source_id: str) -> History | None:
        return History() if source_id == "ahead" else None

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        raise ConflictError("the look ahead is set under Notifications")


class CheckinsSource:
    kind = "checkin"

    def __init__(self, app) -> None:
        self._app = app

    async def assignments(self, since: datetime) -> list[Assignment]:
        if not checkins.on(self._app):
            return []
        store = Checkins.for_app(self._app)
        settings, last = await store.settings(), await store.last(1)
        if not settings.enabled and not last:
            return []
        return [Assignment(self.kind, "all", st.STANDING, "Check-ins", st.SLEEPING if settings.enabled else st.PAUSED, goal="A warm word now and then, inside your hours.",
                           wake_at=settings.next_due_at if settings.enabled else None, last_outcome=OK if last else "", last_at=last[0].made_at if last else None,
                           actions=(st.PAUSE if settings.enabled else st.RESUME,))]

    async def history(self, source_id: str) -> History | None:
        if source_id != "all":
            return None
        return History(tuple(Run(c.id, st.COMPLETED, c.made_at, c.made_at, outcome=OK) for c in await Checkins.for_app(self._app).last(RUNS)))

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        store = Checkins.for_app(self._app)
        s = await store.settings()
        await store.save(enabled=action == st.RESUME, interval_min=s.interval_min, from_hour=s.from_hour, to_hour=s.to_hour, spoken=s.spoken)
        self._app.state.due_scheduler.notify()


def sources(app) -> list:
    return [Routines(app), Watches(app), Brief(app), Calendar(app), CheckinsSource(app)]


