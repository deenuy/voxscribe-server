"""What the right answer to a question about somebody's real days is, worked out from the calendar itself. Pure: it gets entries and gives what has to be said."""
from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, time, timedelta

DAY = (time(8, 0), time(18, 0))         # in which a free stretch counts
LONG_ENOUGH = timedelta(minutes=45)


def on(events: Sequence, day, tz) -> list:
    """The entries with a time that touch this day, in their order."""
    begin = datetime.combine(day, time.min, tz)
    return sorted((e for e in events if not e.all_day and e.start < begin + timedelta(days=1) and e.end > begin), key=lambda e: (e.start, e.end))


def free(events: Sequence, day, tz) -> list[tuple[datetime, datetime]]:
    at, end, out = datetime.combine(day, DAY[0], tz), datetime.combine(day, DAY[1], tz), []
    for e in on(events, day, tz):
        if e.start - at >= LONG_ENOUGH:
            out.append((at, min(e.start.astimezone(tz), end)))
        at = max(at, e.end.astimezone(tz))
    return out + ([(at, end)] if end - at >= LONG_ENOUGH else [])


def overlaps(events: Sequence, day, tz) -> list[tuple]:
    rows = on(events, day, tz)
    return [(a, b) for n, a in enumerate(rows) for b in rows[n + 1:] if b.start < a.end and a.start < b.end]


def times(said: str) -> set[str]:
    """The times of day in an answer, as 24 hours: "2 pm", "2:30 PM" and "14:30" alike."""
    out = set()
    for hour, minute, half in re.findall(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\b", said, re.IGNORECASE):
        out.add(f"{int(hour) % 12 + (12 if half.lower() == 'p' else 0):02d}:{minute or '00'}")
    return out | {f"{int(h):02d}:{m}" for h, m in re.findall(r"\b([01]?\d|2[0-3]):([0-5]\d)\b(?!\s*[ap]\.?m)", said, re.IGNORECASE)}


def wrong(kind: str, said: str, *, events: Sequence = (), titles: Sequence[str] = (), now: datetime) -> list[str]:
    """What is not right, told without a word of the person: only counts."""
    tz, low = now.tzinfo, " ".join(said.casefold().split())
    tomorrow = now.date() + timedelta(days=1)

    def has(title: str) -> bool:
        return " ".join(title.casefold().split()) in low
    if kind in ("reminders", "promises"):
        missing = sum(not has(t) for t in titles[:5])
        return [f"{missing} of the first {len(titles[:5])} are missing"] if missing else []
    if kind == "free_tomorrow":
        found, gaps = times(said), free(events, tomorrow, tz)
        missing = sum(f"{a:%H:%M}" not in found and f"{b:%H:%M}" not in found for a, b in gaps)
        return [f"{missing} of {len(gaps)} free stretches are not told"] if missing and on(events, tomorrow, tz) else []
    if kind == "overlaps_tomorrow":
        pairs = overlaps(events, tomorrow, tz)
        if pairs:
            missing = sum(not (has(a.title) and has(b.title)) for a, b in pairs)
            return [f"{missing} of {len(pairs)} overlaps are not told"] if missing else []
        return [] if re.search(r"\b(?:no|not|none|don't|nothing)\b", low) else ["there is none, and it does not say so"]
    if kind == "week_hours":
        monday = now.date() - timedelta(days=now.weekday())
        hours = sum((e.end - e.start).total_seconds() for n in range(7) for e in on(events, monday + timedelta(days=n), tz)) / 3600
        numbers = [float(x) for x in re.findall(r"\b\d+(?:\.\d+)?\b", said)]
        return [] if any(abs(x - hours) <= 0.5 for x in numbers) else ["the hours are not told or not right"]
    rows = on(events, now.date() if kind == "today" else tomorrow, tz) if kind in ("today", "tomorrow") else sorted((e for e in events if not e.all_day and e.start > now), key=lambda e: e.start)[:1]
    if not rows:
        return [] if re.search(r"\b(?:no|nothing|not|free|clear)\b", low) else ["there is nothing, and it does not say so"]
    found = times(said)
    missing, late = sum(not has(e.title) for e in rows), sum(f"{e.start.astimezone(tz):%H:%M}" not in found for e in rows)
    return [*([f"{missing} of {len(rows)} entries are missing"] if missing else []), *([f"{late} of {len(rows)} times are missing or wrong"] if late else [])]
