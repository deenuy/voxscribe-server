"""Where a brief's outside facts come from: the calendar, mail and the weather (VOX-AGT-016 item 7).

Each source answers with a Reading that says how it went, so that "nothing there" and "could not look"
are never the same thing. A source that raises or takes too long has failed; it never stops the brief.

A connector that can read mail or a calendar joins by one line in SOURCES. app.state.brief_sources
replaces them in tests.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time

from app.local.chief_of_staff.triage import Event
from app.local.connectors import executor as connectors
from app.local.tools import apple, audit, builtin, runtime
from app.local.tools.network import network_decision
from app.local.tools.runtime import CallContext

log = logging.getLogger("app.local.chief_of_staff.sources")

OK, NOT_CONNECTED, FAILED = "ok", "not_connected", "failed"
CALENDAR, MAIL, WEATHER = "calendar", "mail", "weather"
TIMEOUT_S = 4.0


@dataclass(frozen=True)
class Reading:
    state: str
    items: tuple = ()


@dataclass(frozen=True)
class Window:
    """What the brief is about: [start, end), aware, on this device's clock."""

    start: datetime
    end: datetime
    place: str | None = None


Source = Callable[[object, Window], Awaitable[Reading]]


async def calendar(app, window: Window) -> Reading:
    """The calendars of this Mac, through the helper. An imported calendar file (calendar_events) is not
    used: it is out of date the day after, and its import drops the time zone, so its hours are wrong."""
    if await apple.problem(app, "calendar") in _NO_HELPER:
        return Reading(NOT_CONNECTED)
    out = await runtime.call(
        app, builtin.APPLE_EVENTS, {"start": _instant(window.start), "end": _instant(window.end)},
        CallContext(session_id=None, turn_id=None), apple.executor(app, builtin.APPLE_EVENTS))
    if not out.executed:
        return Reading(FAILED)
    zone = window.start.tzinfo

    def at(day_or_instant) -> datetime:
        return (day_or_instant.astimezone(zone) if isinstance(day_or_instant, datetime)
                else datetime.combine(day_or_instant, time(0), zone))

    return Reading(OK, tuple(Event(e.id, e.title, at(e.start), at(e.end), e.all_day, e.calendar) for e in out.items))


# The helper was never set up, or is another person's. Any other trouble is a failure to say.
_NO_HELPER = (apple.ABSENT, apple.NOT_PERMITTED, apple.NOT_THIS_PERSON)


def _instant(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


async def mail(app, window: Window) -> Reading:
    """No mail connector exists yet. When one does it returns triage.Mail items: headers, no bodies."""
    return Reading(NOT_CONNECTED)


async def weather(app, window: Window) -> Reading:
    if not window.place or not (await network_decision(app)).allowed:
        return Reading(NOT_CONNECTED)
    out = await connectors.run(app, builtin.WEATHER, {"place": window.place, "period": "today"},
                               CallContext(session_id=None, turn_id=None))
    if out.executed:
        return Reading(OK, (f"{out.result['summary']} Source: {out.result['source']}.",))
    return Reading(NOT_CONNECTED if out.status == audit.REFUSED else FAILED)


SOURCES: dict[str, Source] = {CALENDAR: calendar, MAIL: mail, WEATHER: weather}


@dataclass(frozen=True)
class Readings:
    calendar: Reading = field(default_factory=lambda: Reading(NOT_CONNECTED))
    mail: Reading = field(default_factory=lambda: Reading(NOT_CONNECTED))
    weather: Reading = field(default_factory=lambda: Reading(NOT_CONNECTED))

    def named(self, state: str) -> list[str]:
        return [n for n in (CALENDAR, MAIL, WEATHER) if getattr(self, n).state == state]


async def read_all(app, window: Window) -> Readings:
    async def one(name: str, source: Source) -> Reading:
        try:
            return await asyncio.wait_for(source(app, window), TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - a source that fails is named, and the brief goes on
            log.warning("brief: source=%s failed error=%s", name, type(exc).__name__)
            return Reading(FAILED)

    found = SOURCES | getattr(app.state, "brief_sources", {})
    return Readings(**dict(zip(found, await asyncio.gather(*(one(n, s) for n, s in found.items())), strict=True)))
