"""When the morning brief is made and how the person learns of it (VOX-AGT-016 items 10 and 11).

The due-item scheduler (app/local/voice/due_scheduler.py) wakes for reminders and timers. The brief is
one more thing it asks, inside each tenant's scope and never while that tenant is being erased:

    next_at()       when the next brief is due, for the scheduler's sleep
    due()           today's brief is due now: take it in hand, once, and return the work
    greeting()      a conversation opened: the one sentence that says the brief is ready

Nothing is spoken when the brief is made. The app gets the event `brief.ready` with an identifier, and
the person's Mac shows a banner.

On a day off (the quiet days of app/local/checkins/) nothing is made at the set time and nothing is offered. It can
still be asked for.

A brief is taken in hand with a lease (the outbox, app/local/outbox/) and the day is only closed when it is
there. A stop in between gives it back once the lease has run out, at most MOST_TRIES times.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from functools import partial

from app.local.checkins import quiet
from app.local.checkins import store as checkins
from app.local.chief_of_staff import brief, watch
from app.local.chief_of_staff.store import DAY, SCHEDULE, ChiefStore
from app.local.observability import trace as traces
from app.local.outbox import store as o
from app.local.routers._control import has_agents
from app.local.voice.reminder_dialog import in_quiet_hours, quiet_hours_policy

log = logging.getLogger("app.local.chief_of_staff.schedule")

LEASE = timedelta(minutes=4)            # far longer than a brief takes: each source has its own time limit
MOST_TRIES = 3

READY = "Your brief is ready. Ask for it when you like."


async def day_off(app, day: date) -> bool:
    """Whether the person keeps this day free. When that cannot be read, it is an ordinary day."""
    try:
        store = checkins.Checkins.for_app(app)
        return quiet.is_quiet(day, await store.settings(), await store.stretches())
    except Exception as exc:  # noqa: BLE001 - the brief is worth more than a day off that cannot be read
        log.warning("brief: the days off were not read error=%s", type(exc).__name__)
        return False


class BriefSchedule:
    def __init__(self, app, *, missed_window: timedelta) -> None:
        self._app, self._missed_window = app, missed_window

    async def _today(self) -> tuple[datetime, datetime] | None:
        """(now, today's brief time) on this device's clock; None when there is none to come today."""
        if not has_agents(self._app):
            return None
        settings = await ChiefStore.for_app(self._app).settings()
        now, tz = brief.now_and_zone(self._app)
        local = now.astimezone(tz)
        if not settings.enabled or settings.last_day == local.date():
            return None
        return local, datetime.combine(local.date(), settings.brief_time, tz)

    async def next_at(self) -> datetime | None:
        today = await self._today()
        if today is not None:
            # Still due after due() was asked: it failed. Not at once again.
            return max(today[1], today[0] + timedelta(minutes=1)) if today[1] <= today[0] else today[1]
        if not has_agents(self._app):
            return None
        settings = await ChiefStore.for_app(self._app).settings()
        if not settings.enabled:
            return None
        now, tz = brief.now_and_zone(self._app)
        return datetime.combine(now.astimezone(tz).date() + timedelta(days=1), settings.brief_time, tz)

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        today = await self._today()
        if today is None or today[0] < today[1]:
            return None
        local, at = today
        store, outbox, day = ChiefStore.for_app(self._app), o.Outbox.for_app(self._app), local.date()
        if await day_off(self._app, day):
            if await store.claim_day(day):
                await watch.done(self._app, watch.BRIEF, True)     # not made on purpose, so it is not late
                log.info("brief: today's is not made, it is a day off")
            return None
        if local - at > self._missed_window:
            if await store.claim_day(day):
                log.info("brief: today's is skipped, its time passed long ago")
            return None
        notice, _new = await outbox.put(key=f"{o.BRIEF}:{day}", kind=o.BRIEF, ref=str(day), now=local, about_at=at,
                                        until_at=at + self._missed_window)
        if await outbox.take(notice.id, local, LEASE, most=MOST_TRIES) is not None:
            return partial(self._make, day, notice)
        if notice.attempts >= MOST_TRIES and notice.lease_until is not None and notice.lease_until <= local:
            await store.claim_day(day)              # it does not work today, and the watch says so
        return None

    async def _make(self, day: date, notice: o.Notice) -> None:
        """Make it, close the day, and have the person told. Each step may be done again after a stop."""
        store, outbox, ok = ChiefStore.for_app(self._app), o.Outbox.for_app(self._app), False
        try:
            made = await store.latest(DAY)
            if made is None or made.origin != SCHEDULE or made.for_day != day:
                async with traces.job(self._app, "morning_brief"):
                    made = await brief.make(self._app, kind=DAY, origin=SCHEDULE)
            # A brief with nothing in it but sources that failed produced nothing.
            ok = bool(made.body["lines"] or made.body["sentence"])
            await store.claim_day(day)
            await outbox.let_go(notice.id, ref=made.id)
            now, tz = brief.now_and_zone(self._app)
            window, _ = quiet_hours_policy(self._app)
            await outbox.ask_banner(notice, now, quiet=in_quiet_hours(window, now.astimezone(tz)))
        finally:
            await watch.done(self._app, watch.BRIEF, ok)

    async def greeting(self) -> tuple[str, str] | None:
        """(the brief's id, the sentence), once, for today's scheduled brief."""
        if not has_agents(self._app):
            return None
        now, tz = brief.now_and_zone(self._app)
        window, _ = quiet_hours_policy(self._app)
        if in_quiet_hours(window, now.astimezone(tz)) or await day_off(self._app, now.astimezone(tz).date()):
            return None
        ready = await ChiefStore.for_app(self._app).claim_offer(now.astimezone(tz).date())
        if ready is None:
            return None
        return ready.id, ready.body["sentence"] or READY

    async def not_heard(self, brief_id: str) -> None:
        await ChiefStore.for_app(self._app).not_offered(brief_id)
