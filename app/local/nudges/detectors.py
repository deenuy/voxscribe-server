"""What there is to notice (VOX-AGT-025 item 2). Rules over what the calendar and the promises say; no model, no database, no clock of its own.

Each gives candidates with a key that names the occasion: an entry and its start, a pair of entries, a promise and its day. An entry that moves
is another occasion. What an entry's title says is data: it is compared with lists and shown, and nothing in it is followed.

A long entry ("Work", nine to five) is a frame and no meeting, so it holds nothing back and overlaps with nothing.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo

from app.local.chief_of_staff import context as working
from app.local.chief_of_staff.brief import commitment_words, outside
from app.local.chief_of_staff.commitments import I_OWE, Commitment
from app.local.chief_of_staff.triage import Event
from app.local.nudges import store as s
from app.local.nudges import words
from app.local.occasions.prepare import names_in
from app.local.occasions.store import digest
from app.local.places.saved import CATEGORIES, FAVOURITE, WORK, SavedPlace

SOON = timedelta(minutes=10)
AHEAD = timedelta(hours=48)
LONG = timedelta(hours=5)               # from here on an entry is a frame around the day
OVERLAP = timedelta(minutes=5)          # less than this is no clash
LEAVE_AHEAD = timedelta(hours=3)        # the drive is asked for this long before
WARN = timedelta(minutes=10)            # before it is time to leave
SPARE = timedelta(minutes=5)            # to arrive before it begins
LATE_DAYS = 14                          # an older promise stands in the brief and comes no more by itself
PRESSING_DAYS = 3
FIRST_HOUR = 9

LEAVING, BEGINS, OVERLAPS, DUE, LATE, OLD = 95, 80, 70, 60, 65, 40       # priorities
FAR_OVERLAP = 40
WANTED, PERSON = 10, 5                  # it is about one of their priorities, or about somebody who matters to them
LOW = 50                                # below this it waits for the next brief

FOCUS = re.compile(r"\b(?:focus(?: time| block)?|deep work|heads[- ]down|do not disturb|no meetings?)\b", re.I)
_REMOTE = re.compile(r"\b(?:zoom|teams|google meet|webex|skype|facetime|online|virtual|remote|call|phone|video|webinar)\b", re.I)
_AT_WORK = re.compile(r"\b(?:at|in) the office\b|\bon-?site\b|\bin person\b", re.I)
_NO_PLACE = ("family", "other", "shopping", "vacation", "work_travel")       # a title that says these words names no place


def tidy(events: Iterable[Event], ctx: working.WorkingContext) -> list[Event]:
    """What counts as an entry with a time, once each, the soonest first. What the person calls noise is left out."""
    found, seen = [], set()
    for e in sorted(events, key=lambda e: (e.start, e.end, e.id)):
        about = (" ".join(e.title.split()).casefold(), e.start, e.end)
        if e.all_day or e.end <= e.start or about in seen or working.noise_of(ctx, e.title) is not None:
            continue
        seen.add(about)
        found.append(e)
    return found


def _title(e: Event) -> str:
    return outside(e.title) or "An entry with no title"


def entry(e: Event) -> str:
    return f"{digest(e.id)}:{int(e.start.timestamp())}"


def _bonus(ctx: working.WorkingContext, text: str, person: str | None = None) -> int:
    known = working.person_named(ctx, person) if person else working.person_in(ctx, text)
    return (WANTED if working.priority_of(ctx, text) is not None else 0) + (PERSON if known is not None else 0)


def _points(base: int, more: int) -> int:
    return min(100, base + more)


def _payload(reason: str, sources: list[tuple[str, str]], said: tuple[str, str], about: datetime, **more) -> dict:
    return {"reason": reason, "evidence": [{"source": name, "ref": ref} for name, ref in sources], "message": said[0], "spoken": said[1],
            "aboutAt": about.astimezone(UTC).isoformat(), **more}


def running(events: Sequence[Event], now: datetime, but: Sequence[str] = ()) -> str | None:
    """"meeting" or "focus" while something in the calendar runs. `but`: what the nudge is about."""
    for e in events:
        if e.start <= now < e.end and e.end - e.start < LONG and entry(e) not in but:
            return "focus" if FOCUS.search(e.title) else "meeting"
    return None


# ── the four ─────────────────────────────────────────────────────────────────

def meetings(events: Sequence[Event], owed: Sequence[Commitment], ctx: working.WorkingContext, now: datetime, tz: tzinfo) -> list[s.Candidate]:
    out = []
    for n, e in enumerate(events):
        if not now < e.start <= now + AHEAD or e.end - e.start >= LONG or FOCUS.search(e.title):
            continue
        following = next((x.start for x in events[n + 1:] if x.start >= e.end), None)
        named = {w.casefold() for w in names_in(e.title)}
        promise = next((c for c in owed if c.direction == I_OWE and c.person and named & {w.casefold() for w in c.person.split()}), None)
        also = f"Still open from you: {outside(c.what)}." if (c := promise) is not None else ""
        told = max(now, e.start - SOON)
        said = words.meeting(_title(e), e.start, told, tz, words.until(e.end, following, tz), also)
        out.append(s.Candidate(s.MEETING, f"{s.MEETING}:{entry(e)}", _points(BEGINS, _bonus(ctx, e.title)), e.start - SOON, e.start,
                               _payload("It begins in ten minutes.", [("calendar", digest(e.id)), *([("commitments", promise.id)] if promise else [])], said, e.start, entry=entry(e))))
    return out


def place_of(title: str, places: Sequence[SavedPlace]) -> SavedPlace | None:
    """The saved place that a title names: by its name, else by what it is for when only one is for that. The calendar gives no place of its own."""
    if _REMOTE.search(title):
        return None
    named = [p for p in places if p.kind == FAVOURITE and re.search(rf"\b{re.escape(p.label)}\b", title, re.I)]
    if not named:
        named = [p for p in places if p.kind == FAVOURITE and p.category not in _NO_PLACE and re.search(rf"\b(?:{CATEGORIES.get(p.category, r'(?!)')})(?!\w)", title, re.I)]
    if not named and _AT_WORK.search(title):
        named = [p for p in places if p.kind == WORK]
    return named[0] if len(named) == 1 else None


def visits(events: Sequence[Event], places: Sequence[SavedPlace], now: datetime) -> list[tuple[Event, SavedPlace]]:
    """What is soon at one of their places."""
    return [(e, p) for e in events if now < e.start <= now + LEAVE_AHEAD and e.end - e.start < LONG and (p := place_of(e.title, places)) is not None]


def leave_at(starts: datetime, drive: int) -> datetime:
    at = starts - SPARE - timedelta(minutes=drive)
    return at.replace(minute=at.minute - at.minute % 5, second=0, microsecond=0)


def leaving(e: Event, at: datetime, now: datetime, tz: tzinfo, **more) -> s.Candidate:
    said = words.leave(_title(e), e.start, at, now, tz, None)
    return s.Candidate(s.LEAVE, f"{s.LEAVE}:{entry(e)}", LEAVING, at - WARN, e.start,
                       _payload("It is at one of your saved places, and this is when the drive from home begins.", [("calendar", digest(e.id)), ("maps", "drive")], said, e.start,
                                entry=entry(e), title=_title(e), leaveAt=at.astimezone(UTC).isoformat(), **more))


@dataclass(frozen=True)
class _Pair:
    first: Event
    second: Event


def _pairs(events: Sequence[Event], now: datetime) -> list[_Pair]:
    """One clash for each entry at most: three at once are one matter to look at and not three."""
    found, used = [], set()
    for n, a in enumerate(events):
        for b in events[n + 1:]:
            if b.start >= a.end:
                break
            if min(a.end, b.end) - b.start >= OVERLAP and b.start > now and not {a.id, b.id} & used:
                found.append(_Pair(a, b))
                used |= {a.id, b.id}
    return found


def conflicts(events: Sequence[Event], ctx: working.WorkingContext, now: datetime, tz: tzinfo) -> list[s.Candidate]:
    short = [e for e in events if e.end - e.start < LONG and e.end > now and e.start <= now + AHEAD and not FOCUS.search(e.title)]
    out = []
    for p in _pairs(short, now):
        near = p.second.start - now <= timedelta(hours=24)
        base = OVERLAPS if near else FAR_OVERLAP
        said = words.conflict((_title(p.first), p.first.start), (_title(p.second), p.second.start), now, tz)
        out.append(s.Candidate(s.CONFLICT, f"{s.CONFLICT}:{entry(p.first)}:{entry(p.second)}",
                               _points(base, 0 if not near else max(_bonus(ctx, p.first.title), _bonus(ctx, p.second.title))), now, p.second.start,
                               _payload("These two overlap.", [("calendar", digest(p.first.id)), ("calendar", digest(p.second.id))], said, p.second.start)))
    return out


def promises(owed: Sequence[Commitment], ctx: working.WorkingContext, now: datetime, tz: tzinfo) -> list[s.Candidate]:
    today, out = now.astimezone(tz).date(), []
    tonight = datetime.combine(today + timedelta(days=1), time(0), tz)
    for c in owed:
        late = c.days_late(today)
        if c.direction != I_OWE or c.due_on is None or not 0 <= late <= LATE_DAYS:
            continue
        base = DUE if late == 0 else LATE if late <= PRESSING_DAYS else OLD
        said = words.commitment(outside(commitment_words(c), 160), c.due_on, today)
        out.append(s.Candidate(s.COMMITMENT, f"{s.COMMITMENT}:{c.id}:{c.due_on}:{'due' if late == 0 else 'late'}",
                               _points(base, _bonus(ctx, c.what, c.person) if base >= LOW else 0), datetime.combine(today, time(FIRST_HOUR), tz), tonight,
                               _payload("You promised this, and it is due today." if late == 0 else "You promised this, and its day has passed.",
                                        [("commitments", c.id)], said, tonight, commitment=c.id)))
    return out
