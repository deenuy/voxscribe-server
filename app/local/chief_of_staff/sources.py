"""Where a brief's facts from outside its own records come from: the calendar, mail, the weather, tasks that are
due, what the routines found and nudges that were held back (VOX-AGT-016 items 7, 15 and 16).

Each source answers with a Reading that says how it went, so that "nothing there" and "could not look"
are never the same thing. A source that raises or takes too long has failed; it never stops the brief.

A connector that can read mail or a calendar joins by one line in SOURCES. app.state.brief_sources
replaces them in tests. Held nudges come from `app.local.nudges.held.held(app)`, dicts with `kind`, `message`
and `ref`; while that module is missing there are none.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from app.local import assembled
from app.local.chief_of_staff.triage import Event
from app.local.connectors import executor as connectors
from app.local.places import weather as maps_weather
from app.local.tools import apple, audit, builtin, runtime
from app.local.tools.network import network_decision
from app.local.tools.runtime import CallContext

log = logging.getLogger("app.local.chief_of_staff.sources")

OK, NOT_CONNECTED, FAILED = "ok", "not_connected", "failed"
CALENDAR, MAIL, WEATHER = "calendar", "mail", "weather"
TASKS, ROUTINES, NUDGES = "tasks", "routines", "nudges"
TIMEOUT_S = 4.0
MOST_READ = 20
_ME = ("me", "myself", "i", "you", "owner")


@dataclass(frozen=True)
class Reading:
    state: str
    items: tuple = ()
    extra: dict | None = None           # the weather's figures, when the source gave them


@dataclass(frozen=True)
class Window:
    """What the brief is about: [start, end), aware, on this device's clock."""

    start: datetime
    end: datetime
    place: str | None = None
    since: datetime | None = None       # routine results from here on; None: the last day


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    due_on: date


@dataclass(frozen=True)
class RoutineResult:
    routine: str
    title: str
    outcome: str                        # "new" or "failed"
    shown: int
    ended_at: datetime
    finds: tuple[str, ...] = ()


@dataclass(frozen=True)
class Nudge:
    ref: str | None
    message: str
    id: str = ""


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
    """The weather code's own order: at the saved home (its address goes to Google Maps only), else for the town set
    for the brief or the one the person lives in."""
    if not (await network_decision(app)).allowed:
        return Reading(NOT_CONNECTED)
    ctx = CallContext(session_id=None, turn_id=None)
    out = await maps_weather.report(app, None, "today", ctx)
    if out is None:
        town = window.place or await assembled.place_of(app)
        if not town:
            return Reading(NOT_CONNECTED)
        out = await maps_weather.report(app, town, "today", ctx)
        if out is None:
            out = await connectors.run(app, builtin.WEATHER, {"place": town, "period": "today"}, ctx)
    if not out.executed:
        return Reading(NOT_CONNECTED if out.status == audit.REFUSED else FAILED)
    try:
        figures = json.loads(out.result.get("forecast") or "null")
    except ValueError:
        figures = None
    return Reading(OK, (f"{out.result['summary']} Source: {out.result['source']}.",),
                   figures if isinstance(figures, dict) else None)


async def _rows(app, sql: str, params: tuple) -> list[tuple]:
    async with app.state.store.pool.connection() as conn:
        return await (await conn.execute(sql, params)).fetchall()


async def tasks(app, window: Window) -> Reading:
    """Open tasks the person wrote whose day is today or past. A task drafted from a recording is a suggestion: it
    counts once the person keeps it, and is then a promise (VOX-AGT-015)."""
    rows = await _rows(
        app, "SELECT id, title, due_date FROM tasks WHERE source = 'manual' AND status <> 'done' AND due_date <= %s"
             " AND (owner IS NULL OR lower(btrim(owner)) = ANY(%s)) ORDER BY due_date, created_at, id LIMIT %s",
        (window.start.date(), list(_ME), MOST_READ))
    return Reading(OK, tuple(Task(str(r[0]), r[1], r[2]) for r in rows))


async def routines(app, window: Window) -> Reading:
    """What the routines that belong in the brief found, or could not do, since then. The tables are read here:
    app.local.ask already uses this package, so it is not imported."""
    since = window.since or window.start - timedelta(days=1)
    rows = await _rows(
        app, "SELECT r.id::text, r.title, x.outcome, x.shown, x.ended_at, x.id::text FROM routine_runs x"
             " JOIN routines r ON r.id = x.routine_id WHERE x.ended_at > %s AND x.outcome IN ('new', 'failed')"
             " AND COALESCE(r.delivery->>'briefing', 'true') <> 'false' ORDER BY x.ended_at DESC LIMIT %s",
        (since, MOST_READ))
    latest: dict[str, tuple] = {}
    for row in rows:
        latest.setdefault(row[0], row)              # the newest time of each routine
    finds: dict[str, list[str]] = {}
    if latest:
        for run, title in await _rows(
                app, "SELECT run_id::text, title FROM routine_items WHERE run_id::text = ANY(%s) AND skipped_at IS NULL"
                     " ORDER BY run_id, position", ([r[5] for r in latest.values()],)):
            finds.setdefault(run, []).append(title)
    return Reading(OK, tuple(RoutineResult(r[0], r[1], r[2], r[3], r[4], tuple(finds.get(r[5], ())[:3]))
                             for r in latest.values()))


async def nudges(app, window: Window) -> Reading:
    """Nudges that were held back for the next brief. The module is named and not imported: it may be missing."""
    name = "app.local.nudges.held"
    try:
        module = importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name is None or not name.startswith(exc.name):
            raise                                   # it is there, and something it needs is not
        return Reading(OK)
    found = await module.held(app)
    return Reading(OK, tuple(Nudge(str(x["ref"]) if x.get("ref") else None, str(x["message"]), str(x.get("id") or ""))
                             for x in list(found)[:MOST_READ]))


SOURCES: dict[str, Source] = {CALENDAR: calendar, MAIL: mail, WEATHER: weather,
                              TASKS: tasks, ROUTINES: routines, NUDGES: nudges}


@dataclass(frozen=True)
class Readings:
    calendar: Reading = field(default_factory=lambda: Reading(NOT_CONNECTED))
    mail: Reading = field(default_factory=lambda: Reading(NOT_CONNECTED))
    weather: Reading = field(default_factory=lambda: Reading(NOT_CONNECTED))
    tasks: Reading = field(default_factory=lambda: Reading(OK))
    routines: Reading = field(default_factory=lambda: Reading(OK))
    nudges: Reading = field(default_factory=lambda: Reading(OK))

    def named(self, state: str) -> list[str]:
        return [n for n in SOURCES if getattr(self, n).state == state]


async def read_one(app, name: str, window: Window) -> Reading:
    """One source, within its own time limit. It never raises."""
    source = getattr(app.state, "brief_sources", {}).get(name) or SOURCES[name]
    try:
        return await asyncio.wait_for(source(app, window), TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - a source that fails is named, and the brief goes on
        log.warning("brief: source=%s failed error=%s", name, type(exc).__name__)
        return Reading(FAILED)


async def read_all(app, window: Window, names: Sequence[str] = tuple(SOURCES)) -> Readings:
    """The named ones, all at once."""
    found = await asyncio.gather(*(read_one(app, n, window) for n in names))
    return Readings(**dict(zip(names, found, strict=True)))
