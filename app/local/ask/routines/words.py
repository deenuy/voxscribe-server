"""The days and the time in what a person says, by rule: "every weekday at 7:30", "each Monday". Nothing is guessed in silence: the
time that is assumed when none is said is in the read-back. And the same as a line of cron, for a routine that is set through the API:
a time of day on chosen weekdays, and nothing else that cron can say."""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.local.ask.aims import AGAIN

DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
EVERY_DAY, WEEKDAYS, WEEKEND = (1, 2, 3, 4, 5, 6, 7), (1, 2, 3, 4, 5), (6, 7)
MORNING, EVENING = 8 * 60, 18 * 60

_AT = re.compile(r"\b(?:at|around|about|by)\s+(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?m\.?|p\.?m\.?|o'?clock)?(?!\w|\s*%)", re.I)
_LEAD = re.compile(r"^(?:(?:please|vox|hey|ok|okay|can you|could you|would you|will you|i want you to|i'd like you to)[\s,]+)*", re.I)


# What is wanted is the thing, and not that it is sent: "send me new jobs in Lyon", "set up an alert for new jobs in Lyon".
_WANTED = re.compile(r"^(?:(?:send|give|show|bring|tell|get|find|check|search|look|alert|notify|update|watch|collect|list)\b(?: me| us)?(?: about| for| of| to| on)?\s+"
                     r"|(?:set up|create|start|make)\s+(?:me\s+)?(?:an?|the)\s+(?:\w+\s+){0,2}?(?:alert|digest|roundup|summary|watch|search|report|list)s?(?: for| of| on| about| to)?\s+)+", re.I)


@dataclass(frozen=True)
class When:
    days: tuple[int, ...]
    minute: int
    said_time: bool = False

    def __str__(self) -> str:
        return f"{days_said(self.days)} at {clock(self.minute)}"


def clock(minute: int) -> str:
    return f"{minute // 60}:{minute % 60:02d}"


def days_said(days: tuple[int, ...]) -> str:
    known = {EVERY_DAY: "every day", WEEKDAYS: "every weekday", WEEKEND: "every weekend day"}
    if tuple(sorted(days)) in known:
        return known[tuple(sorted(days))]
    names = [DAY_NAMES[d - 1] for d in sorted(days)]
    return "every " + (names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}")


def when(text: str) -> When:
    said = text.lower().replace("’", "'")
    named = tuple(n for n, name in enumerate(DAY_NAMES, 1) if re.search(rf"\b{name.lower()}s?\b", said))
    if named:
        days = named
    elif re.search(r"\bweekdays?\b|\bworking days?\b", said):
        days = WEEKDAYS
    elif re.search(r"\bweekends?\b", said):
        days = WEEKEND
    elif re.search(r"\b(?:weekly|once a week|(?:every|each) week)\b", said):
        days = (1,)
    else:
        days = EVERY_DAY
    late = re.search(r"\b(?:evening|night|tonight)\b", said) is not None
    at = _AT.search(said)
    if at is None or int(at[1]) > 24 or int(at[2] or 0) > 59:
        return When(days, EVENING if late else MORNING)
    hour, minute, half = int(at[1]) % 24, int(at[2] or 0), (at[3] or "").replace(".", "")
    if half == "pm" and hour < 12 or not half and late and 1 <= hour <= 11:
        hour += 12
    elif half == "am" and hour == 12:
        hour = 0
    return When(days, hour * 60 + minute, True)


def topic(text: str) -> str:
    """What it is about: the request without when and without who is asked."""
    said = _LEAD.sub("", " ".join(_AT.sub(" ", AGAIN.sub(" ", " ".join(text.split()))).split()).strip(" ,.;:"))
    said = _WANTED.sub("", said).strip(" ,.;:")
    return said or " ".join(text.split())


# ── as a line of cron ────────────────────────────────────────────────────────

_CRON_DAYS = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def _cron_day(said: str) -> int:
    day = _CRON_DAYS[said[:3]] if said[:3] in _CRON_DAYS else int(said)
    if not 0 <= day <= 7:
        raise ValueError(said)
    return day


def from_cron(line: str) -> tuple[tuple[int, ...], int] | None:
    """(the days, 1 Monday to 7 Sunday; minutes after midnight) of "0 8 * * 1-5". None for anything but one time of day on weekdays."""
    parts = line.lower().split() if line.isascii() else []
    if len(parts) != 5 or parts[2] not in ("*", "?") or parts[3] != "*" or not (parts[0].isdigit() and parts[1].isdigit()) or int(parts[0]) > 59 or int(parts[1]) > 23:
        return None
    days: set[int] = set()
    try:
        for piece in parts[4].split(","):
            first, _, last = piece.partition("-")
            lo, hi = (0, 6) if piece in ("*", "?") else (_cron_day(first), _cron_day(last or first))
            if lo > hi:
                return None
            days |= {d or 7 for d in range(lo, hi + 1)}
    except (KeyError, ValueError):
        return None
    return tuple(sorted(days)), int(parts[1]) * 60 + int(parts[0])


def cron(days: tuple[int, ...], minute: int) -> str:
    days = tuple(sorted(set(days)))
    on = "*" if days == EVERY_DAY else "1-5" if days == WEEKDAYS else ",".join(str(d % 7) for d in sorted(days, key=lambda d: d % 7))
    return f"{minute % 60} {minute // 60} * * {on}"
