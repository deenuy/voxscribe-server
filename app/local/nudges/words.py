"""The sentences of a nudge (VOX-AGT-025). Templates; no model takes part. Pure.

    a card on Home      names the entry or the promise: it is the person's own page
    aloud, and on a banner or a phone      names neither. What kind of entry it is comes from a list of plain words, so no title, no name of
                        another person and nothing about health or money is said into a room

One or two sentences and then one offer. The minutes of a drive are Google's: they are said and shown, and not written down.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, tzinfo

from app.local.memory_store.noticed import SENSITIVE
from app.local.nudges import store as s

CALLED = {s.MEETING: "Meeting soon", s.LEAVE: "Time to leave", s.CONFLICT: "Overlaps", s.COMMITMENT: "Promises due"}
ABOUT = {
    s.MEETING: "Ten minutes before something in your calendar begins, with one line about it.",
    s.LEAVE: "Before something at one of your saved places, with the drive from home.",
    s.CONFLICT: "When two entries of the next two days overlap.",
    s.COMMITMENT: "When something you promised is due today or late.",
}
OFFER = {s.MEETING: "Want to go over it?", s.LEAVE: "Want me to say so when it's time to go?", s.CONFLICT: "Want to see both?", s.COMMITMENT: "Want to see it?"}
DO_LABEL = {s.MEETING: "Go over it", s.LEAVE: "Tell me when to go", s.CONFLICT: "Look at both", s.COMMITMENT: "Mark as done"}
SAMPLE = "This is a sample."

# The plain words for what an entry is. Anything else is "a meeting" or "an appointment".
_PLAIN = re.compile(r"\b(interview|class|lesson|lecture|exam|meeting|call|lunch|dinner|breakfast|coffee|party|concert|show|game|practice|flight|train|workshop|seminar|webinar|rehearsal|tour)\b", re.I)
_CARE = re.compile(r"\b(?:dentists?|dental|dr|physio\w*|check-?up|scan|x-?ray|vet|court|lawyer|appointment)\b", re.I)


def plain(title: str, otherwise: str) -> str:
    """What the entry is, in a word that gives nothing away."""
    if SENSITIVE.search(title) or _CARE.search(title):
        return "appointment"
    found = _PLAIN.search(title)
    return found[1].lower() if found else otherwise


def clock(at: datetime, tz: tzinfo) -> str:
    """As it is said: "10", "9:40"."""
    local = at.astimezone(tz)
    return f"{local.hour % 12 or 12}{f':{local.minute:02d}' if local.minute else ''}"


def day(on: date, today: date) -> str:
    days = (on - today).days
    return "today" if days == 0 else "tomorrow" if days == 1 else "yesterday" if days == -1 else f"on {on:%A}" if -7 < days < 7 else f"on {on.day} {on:%B}"


def minutes(n: int) -> str:
    return "one minute" if n == 1 else f"{n} minutes"


def meeting(title: str, starts: datetime, now: datetime, tz: tzinfo, context: str, also: str) -> tuple[str, str]:
    """(for the screen, aloud). `context`: from the calendar alone. `also`: a promise to somebody the title names, for the screen only."""
    left = max(1, round((starts - now) / timedelta(minutes=1)))
    return " ".join(filter(None, (f"“{title}” starts at {clock(starts, tz)}.", context, also))), \
        " ".join(filter(None, (f"Your {plain(title, 'meeting')} starts at {clock(starts, tz)}, in {minutes(left)}.", context)))


def until(ends: datetime, following: datetime | None, tz: tzinfo) -> str:
    """The one line of context."""
    if following is not None and following - ends <= timedelta(minutes=5):
        return f"It runs until {clock(ends, tz)}, and the next one starts right after."
    return f"It runs until {clock(ends, tz)}."


def leave(title: str, starts: datetime, leave_at: datetime, now: datetime, tz: tzinfo, drive: int | None) -> tuple[str, str]:
    """(for the screen, aloud). Without the minutes when nobody holds them any more."""
    go = "it's time to go now" if leave_at - now <= timedelta(minutes=2) else f"leave around {clock(leave_at, tz)}"
    way = f"It's {minutes(drive)} away, so {go}." if drive else f"{go[0].upper()}{go[1:]}."
    return f"“{title}” is at {clock(starts, tz)}. Leave around {clock(leave_at, tz)}.", f"Your {plain(title, 'appointment')} is at {clock(starts, tz)}. {way}"


def conflict(first: tuple[str, datetime], second: tuple[str, datetime], now: datetime, tz: tzinfo) -> tuple[str, str]:
    when = day(first[1].astimezone(tz).date(), now.astimezone(tz).date())
    a, b = clock(first[1], tz), clock(second[1], tz)
    return f"“{first[0]}” at {a} and “{second[0]}” at {b} overlap {when}.", \
        f"Two things begin at {a} {when}." if a == b else f"Two things overlap {when}, one at {a} and one at {b}."


def commitment(what: str, due: date, today: date) -> tuple[str, str]:
    when = f"{'is' if due == today else 'was'} due {day(due, today)}"
    return f"{what.rstrip('.!?')}. It {when}.", f"Something you promised {when}."
