"""Which days a week question is about, in the device's zone.

    "upcoming week", "next 7 days"   the next seven days, from now
    "next week", "coming week"       the coming Monday to the Sunday after it
    "this week", "my week"           now, through Sunday
    "the week after" (a follow-up)   the seven days after the last answer's span
    "what about Thursday" (a follow-up) that day, in the last answer's week

Pure: the clock and the zone are passed in. Wall-clock arithmetic, so a day that is 23 or 25 hours
long keeps its hours.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

NEXT_7 = "next 7 days"
NEXT_WEEK = "next week"
THIS_WEEK = "this week"
AFTER = "the week after"
ONE_DAY = "that day"
OTHER = "that week"

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY_WORD = r"(?:today|tomorrow|" + "|".join(WEEKDAYS) + r")"

_NEXT_7 = re.compile(r"\b(?:upcoming\s+week|(?:next|upcoming|coming)\s+(?:7|seven)\s+days)\b", re.I)
_NEXT_WEEK = re.compile(r"\b(?:next|coming)\s+week\b", re.I)
_THIS_WEEK = re.compile(r"\b(?:this\s+week|my\s+week)\b", re.I)
_DAY = re.compile(rf"\b(?P<day>{_DAY_WORD})\b", re.I)


@dataclass(frozen=True)
class Span:
    """[start, end), aware, in the zone the answer speaks in."""

    start: datetime
    end: datetime
    label: str

    @property
    def days(self) -> float:
        return (self.end.timestamp() - self.start.timestamp()) / 86400


def range_of(text: str) -> str | None:
    """The range the words name, or None. The upcoming week is the next seven days; "next week" is
    Monday to Sunday."""
    if _NEXT_7.search(text):
        return NEXT_7
    if _NEXT_WEEK.search(text):
        return NEXT_WEEK
    if _THIS_WEEK.search(text):
        return THIS_WEEK
    return None


def day_word(text: str) -> str | None:
    """The day the words name, in lower case: a weekday, "today" or "tomorrow"."""
    found = _DAY.search(text)
    return found["day"].lower() if found else None


def midnight(day: date, tz: tzinfo) -> datetime:
    return datetime.combine(day, time(0), tzinfo=tz)


def _wall(moment: datetime, days: int) -> datetime:
    """The same wall-clock time, a number of days on (keeps the hour across a change of time)."""
    return (moment.replace(tzinfo=None) + timedelta(days=days)).replace(tzinfo=moment.tzinfo)


def named(now: datetime, tz: tzinfo) -> dict[str, Span]:
    """The three ranges a person names, as they stand at `now`."""
    here = now.astimezone(tz)
    monday = here.date() - timedelta(days=here.date().weekday())
    coming = monday + timedelta(days=7)
    return {
        NEXT_7: Span(here, _wall(here, 7), NEXT_7),
        THIS_WEEK: Span(here, midnight(coming, tz), THIS_WEEK),
        NEXT_WEEK: Span(midnight(coming, tz), midnight(coming + timedelta(days=7), tz), NEXT_WEEK),
    }


def after(span: Span) -> Span:
    """The seven days after a span. After "this week" that is next week."""
    return Span(span.end, _wall(span.end, 7), AFTER)


def one_day(now: datetime, tz: tzinfo, word: str, within: Span | None) -> Span | None:
    """The day a follow-up names. A weekday is its first date in the span that was answered last,
    else the next such day from today. "today" starts at now, so it is the rest of today."""
    here = now.astimezone(tz)
    today = here.date()
    if word in ("today", "tomorrow"):
        day = today + timedelta(days=0 if word == "today" else 1)
    else:
        wanted = WEEKDAYS.index(word)
        first = within.start.astimezone(tz).date() if within is not None else today
        first = max(first, today)
        day = next((first + timedelta(days=n) for n in range(8)
                    if (first + timedelta(days=n)).weekday() == wanted), None)
        if day is None:
            return None
        if within is not None and day >= within.end.astimezone(tz).date():
            return None
    start = here if day == today else midnight(day, tz)
    return Span(start, midnight(day + timedelta(days=1), tz), ONE_DAY)


def weekday_name(day: date, today: date) -> str:
    """"Today", "Tomorrow", or the day's name, for speech."""
    gap = (day - today).days
    if gap == 0:
        return "Today"
    if gap == 1:
        return "Tomorrow"
    return WEEKDAYS[day.weekday()].capitalize()


__all__ = ["AFTER", "NEXT_7", "NEXT_WEEK", "ONE_DAY", "OTHER", "Span", "THIS_WEEK", "WEEKDAYS", "after",
           "day_word", "midnight", "named", "one_day", "range_of", "weekday_name"]
