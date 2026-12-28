"""When the morning brief is made and how the person learns of it (VOX-AGT-016 items 10 and 11).

The due-item scheduler (app/local/voice/due_scheduler.py) wakes for reminders and timers. The brief is
one more thing it asks, inside each tenant's scope and never while that tenant is being erased:

    next_at()       when the next brief is due, for the scheduler's sleep
    due()           today's brief is due now: take it in hand, once, and return the work
    greeting()      a conversation opened: the one sentence that says the brief is ready

Nothing is spoken when the brief is made. The app gets the event `brief.ready` with an identifier.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from app.local.chief_of_staff import brief, watch
from app.local.chief_of_staff.store import DAY, SCHEDULE, ChiefStore
from app.local.observability import trace as traces
from app.local.routers._control import has_agents
from app.local.voice.reminder_dialog import in_quiet_hours, quiet_hours_policy

log = logging.getLogger("app.local.chief_of_staff.schedule")

READY = "Your brief is ready. Ask for it when you like."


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
        if not await ChiefStore.for_app(self._app).claim_day(local.date()):
            return None
        if local - at > self._missed_window:
            log.info("brief: today's is skipped, its time passed long ago")
            return None
        return self._make

    async def _make(self) -> None:
        ok = False
        try:
            async with traces.job(self._app, "morning_brief"):
                made = await brief.make(self._app, kind=DAY, origin=SCHEDULE)
            # A brief with nothing in it but sources that failed produced nothing.
            ok = bool(made.body["lines"] or made.body["sentence"])
        finally:
            await watch.done(self._app, watch.BRIEF, ok)

    async def greeting(self) -> tuple[str, str] | None:
        """(the brief's id, the sentence), once, for today's scheduled brief."""
        if not has_agents(self._app):
            return None
        now, tz = brief.now_and_zone(self._app)
        window, _ = quiet_hours_policy(self._app)
        if in_quiet_hours(window, now.astimezone(tz)):
            return None
        ready = await ChiefStore.for_app(self._app).claim_offer(now.astimezone(tz).date())
        if ready is None:
            return None
        return ready.id, ready.body["sentence"] or READY

    async def not_heard(self, brief_id: str) -> None:
        await ChiefStore.for_app(self._app).not_offered(brief_id)
