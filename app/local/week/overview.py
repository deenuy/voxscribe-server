"""The facts of a stretch of days: counts, hours, load, the busiest and lightest day, conflicts, free
blocks, highlights and travel. Computed here in code from the calendar's entries; no model counts,
chooses or ranks anything. The result is the tool's answer (week_overview), which voice and chat both
read from.

Entries come from the calendar helper, which already expands repeating events into their days and
leaves out cancelled and declined ones. What is left here is merged when the same entry stands in two
calendars, and an entry that overlaps another counts once in the booked hours.

All arithmetic on instants is done in UTC, so a change of the clock inside the span keeps the hours
right (two datetimes in one zone compare and subtract by wall-clock time). The device zone is used to
find days, working hours and the text that is returned.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from app.local.week.ranges import Span, midnight

WORK_START, WORK_END = time(9, 0), time(17, 0)   # the hours a free block is looked for in
FREE_MIN = timedelta(minutes=90)                 # a free block is at least this long
LIGHT_BELOW_H = 6.0                              # booked hours in seven days: light below this
BUSY_FROM_H = 20.0                               # busy from this many booked hours in seven days
HIGHLIGHTS = 3
TITLE_CHARS = 200


@dataclass(frozen=True)
class Ev:
    """One entry. `place` and `online` come from a source that sends them; the calendar helper does
    not, so for it every entry is of unknown kind and no travel is worked out."""

    id: str
    title: str
    calendar: str
    start: datetime | date
    end: datetime | date
    all_day: bool
    place: str | None = None
    online: bool = False
    recurring: bool = False     # the calendar says it repeats
    tentative: bool = False     # the calendar says it is tentative

    @property
    def kind(self) -> str:
        if self.online:
            return "online"
        return "in_person" if self.place else "unknown"


@dataclass
class _Item:
    ev: Ev
    s: datetime | None      # timed: the start, in UTC
    e: datetime | None      # timed: the end, in UTC
    local_s: datetime | None
    first: date             # the first day it stands on, in the device zone
    last: date              # the last day, inclusive
    recurring: bool = False


def _day_of(moment: datetime | date, tz: tzinfo) -> date:
    if isinstance(moment, datetime):
        return moment.astimezone(tz).date()
    return moment


def _items(events: Iterable[Ev], span: Span, tz: tzinfo) -> list[_Item]:
    """The entries that touch the span, once each. An entry in two calendars is one entry when its
    title and times are the same."""
    span_s, span_e = span.start.astimezone(UTC), span.end.astimezone(UTC)
    first_day = span.start.astimezone(tz).date()
    last_day = (span.end.astimezone(tz) - timedelta(microseconds=1)).date()
    seen: set[tuple] = set()
    out: list[_Item] = []
    for ev in events:
        if ev.all_day:
            start, end = _day_of(ev.start, tz), _day_of(ev.end, tz)
            if not (start <= last_day and end > first_day):
                continue
            key = (ev.title.casefold(), start, end, True)
            if key in seen:
                continue
            seen.add(key)
            out.append(_Item(ev, None, None, None, max(start, first_day), min(end - timedelta(days=1), last_day)))
            continue
        s, e = ev.start.astimezone(UTC), ev.end.astimezone(UTC)
        inside = s < span_e and (e > span_s if e > s else span_s <= s < span_e)
        if not inside:
            continue
        key = (ev.title.casefold(), s, e, False)
        if key in seen:
            continue
        seen.add(key)
        local_s = s.astimezone(tz)
        last_moment = (e - timedelta(microseconds=1)) if e > s else s
        out.append(_Item(ev, s, e, local_s, max(local_s.date(), first_day),
                         min(last_moment.astimezone(tz).date(), last_day)))
    out.sort(key=lambda i: (i.ev.all_day is False, i.s or span_s, i.ev.title.casefold(), i.ev.id))
    # A title at one time of day on two or more days is a routine: it ranks last.
    days_at: dict[tuple, set[date]] = {}
    for i in out:
        if i.local_s is not None:
            days_at.setdefault((i.ev.title.casefold(), i.local_s.time()), set()).add(i.local_s.date())
    for i in out:
        if i.ev.recurring or (i.local_s is not None and len(days_at[(i.ev.title.casefold(), i.local_s.time())]) >= 2):
            i.recurring = True
    return out


def _merge(spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[tuple[datetime, datetime]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _hours(spans: list[tuple[datetime, datetime]]) -> float:
    return sum((e - s).total_seconds() for s, e in _merge(spans)) / 3600


def _at(moment: datetime | date, tz: tzinfo) -> str:
    """An instant in the device zone, with its offset; a whole day as its date."""
    if isinstance(moment, datetime):
        return moment.astimezone(tz).isoformat()
    return moment.isoformat()


def _days(span: Span, tz: tzinfo) -> list[date]:
    first = span.start.astimezone(tz).date()
    last = (span.end.astimezone(tz) - timedelta(microseconds=1)).date()
    count = (last - first).days + 1
    return [first + timedelta(days=n) for n in range(max(count, 1))]


def _load(booked: float, span: Span) -> str:
    days = (span.end.astimezone(UTC) - span.start.astimezone(UTC)).total_seconds() / 86400
    seven = booked * 7 / max(days, 1e-9)
    if seven < LIGHT_BELOW_H:
        return "light"
    return "busy" if seven >= BUSY_FROM_H else "moderate"


def _free(day: date, span: Span, tz: tzinfo, busy: list[tuple[datetime, datetime]]) -> list[dict]:
    """The gaps of at least FREE_MIN in the working hours of `day`, within the span (all in UTC)."""
    lo = max(datetime.combine(day, WORK_START, tzinfo=tz).astimezone(UTC), span.start.astimezone(UTC))
    hi = min(datetime.combine(day, WORK_END, tzinfo=tz).astimezone(UTC), span.end.astimezone(UTC))
    if hi <= lo:
        return []
    clipped = [(max(s, lo), min(e, hi)) for s, e in busy if min(e, hi) > max(s, lo)]
    blocks, cursor = [], lo
    for s, e in _merge(clipped) + [(hi, hi)]:
        if s - cursor >= FREE_MIN:
            blocks.append({"start": _at(cursor, tz), "end": _at(s, tz)})
        cursor = max(cursor, e)
    return blocks


def _event_json(item: _Item, tz: tzinfo, travel: Mapping[str, Mapping] | None) -> dict:
    ev = item.ev
    leave = None
    got = (travel or {}).get(ev.id) if ev.kind == "in_person" else None
    if got is not None and item.s is not None:
        leave = {"origin": "home", "distance_km": got["distance_km"], "duration_min": got["duration_min"],
                 "leave_by": _at(item.s - timedelta(minutes=got["duration_min"]), tz)}
    return {"event_id": ev.id, "title": ev.title[:TITLE_CHARS],
            "start": _at(item.s, tz) if item.s is not None else item.first.isoformat(),
            "end": _at(item.e, tz) if item.e is not None else (item.last + timedelta(days=1)).isoformat(),
            "all_day": item.s is None, "kind": ev.kind, "recurring": item.recurring, "tentative": ev.tentative,
            "travel": leave}


def build(events: Iterable[Ev], span: Span, *, now: datetime, tz: tzinfo,
          travel: Mapping[str, Mapping] | None = None, pairs: Mapping[tuple[str, str], Mapping] | None = None,
          due: Sequence[Mapping] = (), missing: Sequence[str] = (), truncated: bool = False) -> dict:
    """The week_overview answer for `span`. `travel` maps an entry's id to {distance_km, duration_min}
    from home, for the in-person entries that have a route (the leave-by time). `pairs` maps two entries'
    ids, (first, second), to {duration_min} for the trip from the first's place to the second's; a trip
    longer than the gap between them is a travel clash. `due` holds the reminders due in the span, and
    `missing` the sources that could not be read."""
    items = _items(events, span, tz)
    timed = [i for i in items if i.s is not None]
    span_s, span_e = span.start.astimezone(UTC), span.end.astimezone(UTC)
    spans = [(max(i.s, span_s), min(i.e, span_e)) for i in timed if i.e > i.s]
    days = _days(span, tz)
    per_day_h: dict[date, float] = {}
    busy_by_day: dict[date, list[tuple[datetime, datetime]]] = {}
    for day in days:
        lo = max(midnight(day, tz).astimezone(UTC), span_s)
        hi = min(midnight(day + timedelta(days=1), tz).astimezone(UTC), span_e)
        inside = [(max(s, lo), min(e, hi)) for s, e in spans if min(e, hi) > max(s, lo)]
        busy_by_day[day] = inside
        per_day_h[day] = _hours(inside)

    conflicts = []
    ordered = [i for i in timed if i.e > i.s]
    for a_n, a in enumerate(ordered):
        for b in ordered[a_n + 1:]:
            if b.s >= a.e:
                break
            conflicts.append({"event_ids": [a.ev.id, b.ev.id], "type": "overlap"})
    for a, b in zip(timed, timed[1:], strict=False):
        got = (pairs or {}).get((a.ev.id, b.ev.id))
        if got is None or b.s < a.e or b.e <= b.s:
            continue
        if b.s - a.e < timedelta(minutes=got["duration_min"]):
            conflicts.append({"event_ids": [a.ev.id, b.ev.id], "type": "travel"})

    free_by_day = {day: _free(day, span, tz, busy_by_day[day]) for day in days}
    free_count = sum(len(v) for v in free_by_day.values())

    event_days: dict[date, list[dict]] = {day: [] for day in days}
    for item in items:
        for day in days:
            if item.first <= day <= item.last:
                event_days[day].append(_event_json(item, tz, travel))

    booked = _hours(spans)
    busiest = lightest = None
    if items:
        busy_days = [d for d in days if per_day_h[d] > 0]
        busiest = max(busy_days, key=lambda d: (per_day_h[d], -d.toordinal())) if busy_days else None
        lightest = min(days, key=lambda d: (per_day_h[d], d.toordinal()))

    highlights = _highlights(items, conflicts)
    status = "partial" if truncated else ("empty" if not items else "ok")
    return {
        "status": status,
        "range": {"label": span.label, "start": _at(span.start, tz), "end": _at(span.end, tz), "tz": _zone_name(tz)},
        "summary": {"event_count": len(items), "booked_hours": round(booked, 2),
                    "load": _load(booked, span),
                    "busiest_day": busiest.isoformat() if busiest else None,
                    "lightest_day": lightest.isoformat() if items and lightest else None,
                    "conflict_count": len(conflicts), "free_block_count": free_count},
        "highlights": highlights,
        "days": [{"date": d.isoformat(), "event_count": len(event_days[d]), "booked_hours": round(per_day_h[d], 2),
                  "events": event_days[d], "free_blocks": free_by_day[d]} for d in days],
        "conflicts": conflicts,
        "due": sorted(({"id": d["id"], "title": d["title"], "due": d["due"], "source": d["source"]} for d in due),
                      key=lambda d: (d["due"], d["id"])),
        "sources_missing": list(missing),
        "computed_at": _at(now, tz),
    }


def unavailable(span: Span, *, now: datetime, tz: tzinfo) -> dict:
    """The answer when the calendar could not be read: nothing is said to be free (M3)."""
    return {
        "status": "unavailable",
        "range": {"label": span.label, "start": _at(span.start, tz), "end": _at(span.end, tz), "tz": _zone_name(tz)},
        "summary": {"event_count": None, "booked_hours": None, "load": None, "busiest_day": None,
                    "lightest_day": None, "conflict_count": None, "free_block_count": None},
        "highlights": [], "days": [], "conflicts": [], "due": [],
        "sources_missing": ["calendar"], "computed_at": _at(now, tz),
    }


def _highlights(items: list[_Item], conflicts: list[dict]) -> list[dict]:
    """Up to three: conflicts first, then the entries at a place, then one-off entries in time order,
    and routine entries last."""
    picked: list[dict] = []
    seen: set[str] = set()

    def add(event_id: str, reason: str) -> None:
        if event_id not in seen and len(picked) < HIGHLIGHTS:
            seen.add(event_id)
            picked.append({"event_id": event_id, "reason": reason})

    for c in conflicts:
        for event_id in c["event_ids"]:
            add(event_id, "conflict" if c["type"] == "overlap" else "travel")
    for item in items:
        if item.ev.kind == "in_person" and not item.recurring:
            add(item.ev.id, "in_person")
    for item in items:
        if not item.recurring:
            add(item.ev.id, "one_off")
    for item in items:
        add(item.ev.id, "routine")
    return picked


def _zone_name(tz: tzinfo) -> str:
    return str(getattr(tz, "key", "") or tz)
