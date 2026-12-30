"""How today's calendar is laid out: what is still ahead, what overlaps, and what is free. Pure functions of the
entries that sources.calendar gave; no second reading of a calendar.

The hours and the shortest free block are those of the week overview, so that its functions can take the place
of these.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta, tzinfo

from app.local.chief_of_staff.triage import Event

WORK_START, WORK_END = time(9), time(17)    # the hours a free block is looked for in
FREE_MIN = timedelta(minutes=90)


def ahead(events: Sequence[Event], now: datetime) -> list[Event]:
    """Those that have not ended, once each (the same title and hours in two calendars are one), in time order."""
    seen, out = set(), []
    for e in sorted(events, key=lambda e: (e.start, e.end, e.title.casefold(), e.id)):
        key = (e.title.casefold(), e.start, e.end, e.all_day)
        if key in seen or (e.end <= now and e.end != e.start):
            continue
        seen.add(key)
        out.append(e)
    return out


def timed(events: Sequence[Event]) -> list[Event]:
    return [e for e in events if not e.all_day]


def conflicts(events: Sequence[Event]) -> list[tuple[Event, Event]]:
    """Each pair that runs at the same time. An all-day entry clashes with nothing."""
    busy = sorted((e for e in timed(events) if e.end > e.start), key=lambda e: (e.start, e.end, e.id))
    found = []
    for n, first in enumerate(busy):
        for second in busy[n + 1:]:
            if second.start >= first.end:
                break
            found.append((first, second))
    return found


def free_blocks(events: Sequence[Event], now: datetime, day: date, tz: tzinfo) -> list[tuple[datetime, datetime]]:
    """The free stretches of the working hours that are left on that day."""
    low = max(datetime.combine(day, WORK_START, tz), now.astimezone(tz))
    high = datetime.combine(day, WORK_END, tz)
    blocks, cursor = [], low
    for e in sorted((e for e in timed(events) if e.end > e.start), key=lambda e: (e.start, e.end)):
        start, end = e.start.astimezone(tz), e.end.astimezone(tz)
        if end <= cursor or start >= high:
            continue
        if start - cursor >= FREE_MIN:
            blocks.append((cursor, start))
        cursor = max(cursor, end)
    if high - cursor >= FREE_MIN:
        blocks.append((cursor, high))
    return blocks
