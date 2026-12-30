"""Quiet days: no check-in comes (VOX-RPL-018). Reminders and timers still do, and Vox answers as always.

A day is quiet when it is in a stretch the person set, or on a weekday that they always keep free, unless they said that day that they are back.
Days are on this device's clock. When the quiet ends, the next check-in is due an interval later: nothing is made up for.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta

from app.local import assembled
from app.local.checkins import store as s
from app.local.context import device_zone, zone

log = logging.getLogger(__name__)

MOST_STRETCHES = 20
LONGEST = 366
_VOX = r"^(?:(?:hey|ok|okay)[ ,]+)?(?:vox[ ,]+)?(?:please[ ,]+)?"
_OFF = re.compile(_VOX + r"(?:(?:you can |you may )?(?:take|have) the day off(?: today)?|no (?:more )?check[- ]?ins? (?:for )?today)[ .!]*$", re.I)
_BACK = re.compile(_VOX + r"i(?:'|’)?(?:m| am) back(?: now| again)?[ .!]*$", re.I)
SAID_OFF = "All right, I'll keep quiet today. Your reminders still come."
SAID_BACK = "Welcome back. It's good to have you here."
NOT_DONE = "I couldn't change that just now."


def today_of(app, now: datetime | None = None) -> date:
    return (now or assembled.now_of(app)).astimezone(zone(device_zone(getattr(app.state, "settings", None)))).date()


def is_quiet(day: date, settings: s.Settings, stretches: Sequence[s.Stretch]) -> bool:
    if settings.back_on == day:
        return False
    return day.weekday() in settings.quiet_weekdays or any(q.from_day <= day <= q.to_day for q in stretches)


def last_day(today: date, settings: s.Settings, stretches: Sequence[s.Stretch]) -> date | None:
    """The last of the quiet days that follow each other from today on. None: today is not quiet."""
    if not is_quiet(today, settings, stretches):
        return None
    day = today
    while is_quiet(day + timedelta(days=1), settings, stretches) and day - today < timedelta(days=2 * LONGEST):
        day += timedelta(days=1)
    return day


async def until(app, store: s.Checkins, settings: s.Settings, now: datetime) -> date | None:
    return last_day(today_of(app, now), settings, await store.stretches())


def _plan_anew(app) -> None:
    scheduler = getattr(app.state, "due_scheduler", None)
    if scheduler is not None:
        scheduler.notify()


async def add(app, from_day: date, to_day: date, label: str = "") -> None:
    store = s.Checkins.for_app(app)
    await store.add_stretch(from_day, to_day, label)
    await store.set(next_due_at=None, **({"back_on": None} if from_day <= today_of(app) <= to_day else {}))
    _plan_anew(app)


async def changed(app, **columns) -> None:
    """Something about the quiet days changed: the next check-in is planned anew."""
    await s.Checkins.for_app(app).set(next_due_at=None, **columns)
    _plan_anew(app)


async def back(app) -> None:
    """The person is back: today is not quiet, and a stretch that holds today ended yesterday. Later ones stay."""
    today = today_of(app)
    await s.Checkins.for_app(app).end_stretches(today)
    await changed(app, back_on=today)


async def said(app, text: str) -> str | None:
    """"Take the day off" and "I'm back": Vox's answer, or None when the words are something else or change nothing."""
    from app.local.checkins import schedule

    off, here = _OFF.match(text.strip()), _BACK.match(text.strip())
    if not (off or here) or not schedule.on(app):
        return None
    try:
        store = s.Checkins.for_app(app)
        settings, today = await store.settings(), today_of(app)
        if not settings.enabled:
            return None
        quiet_now = is_quiet(today, settings, await store.stretches())
        if off:
            if not quiet_now:
                await add(app, today, today)
            return SAID_OFF
        if not quiet_now:
            return None
        await back(app)
        return SAID_BACK
    except Exception as exc:  # noqa: BLE001 - said as not done, and never as done
        log.warning("checkins: the quiet day was not changed error=%s", type(exc).__name__)
        return NOT_DONE


async def typed(app, text: str) -> list[str] | None:
    line = await said(app, text)
    return None if line is None else [line]
