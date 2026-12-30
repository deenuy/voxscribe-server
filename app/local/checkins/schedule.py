"""When a check-in is due, whether it may come now, and what became of the last one.

One of the due scheduler's keepers (app.state.also_due): it is asked at least once a minute, in each person's scope. The time
of the next one is kept in the database, so a restart makes no second one and none is made up for.

The gate, the cheapest question first. All must hold:

    it is switched on, and the person turned it on
    the hour is inside their hours
    it is not put off
    nobody speaks with Vox, and nobody did in the last half hour, by voice or in writing
    nothing in the calendar runs now or begins within ten minutes
    with nudges switched on: the day's four, which both share, are not used up (budget.py)

When one does not hold, the next try is a quarter of an hour later. The device then asks itself what only it can know (the
screen is locked, the person is away, another app has the microphone) and says so when it cannot show it (routes of
app/local/routers/checkins.py).
"""
from __future__ import annotations

import logging
import random
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, time, timedelta

from app.local import assembled, events
from app.local.checkins import budget, compose, quiet
from app.local.checkins import store as s
from app.local.context import device_zone, zone
from app.local.moods import service as moods
from app.local.tools.network import product_mode
from app.local.voice import replying

log = logging.getLogger(__name__)

DUE_EVENT = "checkin.due"
JITTER_MIN = 10
RETRY = timedelta(minutes=15)
LATER = timedelta(hours=2)
QUIET_DAY = "quiet_day"
QUIET_BEFORE = timedelta(minutes=30)
BEFORE_ENTRY = timedelta(minutes=10)
_STRAIN = re.compile(r"\b(?:i'?m|i am|i feel|feeling)\s+(?:so |really |very |a bit |pretty |quite |kind of )?(?:stressed|overwhelmed|exhausted|anxious|worn out|burn(?:ed|t) out|swamped)\b", re.I)


def on(app) -> bool:
    settings = getattr(getattr(app, "state", None), "settings", None)
    return bool(getattr(settings, "checkins", False)) and product_mode(app) == "personal"


def _local(app, now: datetime) -> datetime:
    return now.astimezone(zone(device_zone(getattr(app.state, "settings", None))))


def after(settings: s.Settings, now: datetime, local: datetime, rng: random.Random, every: float = 1.0) -> datetime:
    """The next one: an interval from now, a few minutes more or less. Twice as long for the rest of a day on which two went unanswered,
    and `every` times as long in a mood that wants fewer."""
    minutes = int(settings.interval_min * (2 if settings.slowed_on == local.date() else 1) * every)
    return now + timedelta(minutes=max(5, minutes + rng.randint(-JITTER_MIN, JITTER_MIN)))


def in_hours(settings: s.Settings, local: datetime) -> bool:
    return settings.from_hour <= local.hour < settings.to_hour


async def blocked_by(app, store: s.Checkins, settings: s.Settings, now: datetime) -> str | None:
    """The first reason why none may come now, as a code, or None."""
    if await quiet.until(app, store, settings, now) is not None:
        return QUIET_DAY
    if not in_hours(settings, _local(app, now)):
        return "outside_hours"
    if settings.snoozed_until is not None and settings.snoozed_until > now:
        return "put_off"
    if not await replying.quiet(app, for_s=QUIET_BEFORE.total_seconds(), at_most_s=0):
        return "speaking"
    if await store.talked_since(now - QUIET_BEFORE):
        return "talked_lately"
    if await store.in_calendar(now, now + BEFORE_ENTRY):
        return "calendar"
    return None


class Keeper:
    def __init__(self, app, rng: random.Random | None = None) -> None:
        self._app, self._rng = app, rng or random.Random()

    async def next_at(self) -> datetime | None:
        if not on(self._app):
            return None
        settings = await s.Checkins.for_app(self._app).settings()
        if not settings.enabled:
            return None
        now = assembled.now_of(self._app)
        return max(settings.next_due_at or now, now + timedelta(seconds=1))

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if not on(self._app):
            return None
        store = s.Checkins.for_app(self._app)
        settings = await store.settings()
        if not settings.enabled:
            return None
        now = assembled.now_of(self._app)
        if settings.next_due_at is None:                # just turned on: the first comes an interval from now
            await store.set(next_due_at=after(settings, now, _local(self._app, now), self._rng))
            return None
        return self._one if settings.next_due_at <= now else None

    async def _one(self) -> None:
        store, now = s.Checkins.for_app(self._app), assembled.now_of(self._app)
        await self._settle(store, now)
        settings = await store.settings()
        mood = await moods.for_checkin(self._app)
        if (why := await blocked_by(self._app, store, settings, now) or (None if mood.enabled else "mood") or await budget.full(self._app, now, checkin=True)) is not None:
            await store.set(next_due_at=await self._after_quiet(store, settings, now) if why == QUIET_DAY else now + RETRY)
            log.info("checkins: not now reason=%s", why)
            return
        made = await make(self._app, store, settings, now, self._rng, mood=mood)
        await store.set(next_due_at=after(settings, now, _local(self._app, now), self._rng, mood.every))
        events.publish(DUE_EVENT, {"checkinId": made, "spoken": settings.spoken and mood.aloud})
        log.info("checkins: made id=%s", made)

    async def _after_quiet(self, store: s.Checkins, settings: s.Settings, now: datetime) -> datetime:
        """The first hour of the first day that is not quiet: nothing is tried, and nothing piles up, until then."""
        last = await quiet.until(self._app, store, settings, now) or _local(self._app, now).date()
        return datetime.combine(last + timedelta(days=1), time(settings.from_hour), _local(self._app, now).tzinfo)

    async def _settle(self, store: s.Checkins, now: datetime) -> None:
        """What became of the earlier ones. Two unanswered in a row today: half as often for the rest of the day."""
        await store.lapse()
        today = _local(self._app, now).date()
        told = [c for c in await store.last(6) if c.state != s.BLOCKED and _local(self._app, c.made_at).date() == today]
        if len(told) >= 2 and all(c.state == s.IGNORED for c in told[:2]):
            await store.set(slowed_on=today)


async def make(app, store: s.Checkins, settings: s.Settings, now: datetime, rng: random.Random | None = None, *, keep: bool = True, mood=None) -> str:
    """Write one and keep it. Its identifier; with `keep` off, its words, kept nowhere (for "Preview one")."""
    local = _local(app, now)
    earlier = await store.last()
    try:
        name = (await assembled.parts(app)).get("name", "")
    except Exception:  # noqa: BLE001 - without the name, then
        name = ""
    try:
        day = await store.day_shape(now, now + timedelta(hours=max(1, 24 - local.hour)))
    except Exception:  # noqa: BLE001 - without the day, then
        day = ""
    mood = mood or await moods.for_checkin(app)
    written = await compose.write(app, name=name, now=local, day=day, strained=settings.strained_on == local.date(),
                                  earlier=[c.text for c in earlier], last_styles=[c.style for c in earlier], rng=rng, manner=mood.persona, only=mood.styles)
    log.info("checkins: written by=%s style=%s mood=%s", written.by, written.style, mood.mood or "none")
    return await store.make(written.text, written.style, mood.mood, mood.source) if keep else written.text


def heard(app, text: str) -> None:
    """A turn's words, looked at by rule: "I'm stressed" is remembered for the check-ins of this day only. Beside the turn."""
    if not on(app) or not _STRAIN.search(text):
        return
    import asyncio

    async def note() -> None:
        try:
            now = assembled.now_of(app)
            await s.Checkins.for_app(app).set(strained_on=_local(app, now).date())
        except Exception as exc:  # noqa: BLE001 - costs the gentler word and nothing else
            log.info("checkins: strain not noted (%s)", type(exc).__name__)

    held = getattr(app.state, "checkin_jobs", None)
    if held is None:
        held = app.state.checkin_jobs = set()
    job = asyncio.get_running_loop().create_task(note(), name="checkin-strain")
    held.add(job)
    job.add_done_callback(held.discard)
