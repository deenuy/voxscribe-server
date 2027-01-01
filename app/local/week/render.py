"""How a time and a title are given, in writing and aloud. The facts stay what they are until here: a moment is a datetime and a title is the
calendar's own, and only the last step turns them into words for the eye or for the ear.

    format_time(...)     "1:00 PM"                 | "one in the afternoon"
    format_moment(...)   "today at 1:00 PM"        | "today at one in the afternoon"
    format_span(...)     "1:00 PM to 4:00 PM"      | "one to four this afternoon"
    format_free(...)     free time, to the quarter of an hour. One that has begun is "from now until 4:00 PM" | "from now until four"
    format_title(...)    a long title as somebody would say it in passing: "Design review: Q3 roadmap with the platform team (Zoom)" is "Design review"

The time of an entry is never rounded. Free time is: nobody plans to the minute.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, tzinfo

from app.local.counting import form
from app.local.voice import spoken_time as st

CHAT, VOICE = "chat", "voice"
NO_TITLE = "something with no title"
QUARTER = 15
BEGUN = timedelta(minutes=10)           # free time that begins this soon has begun
TITLE_WORDS, SHORT_TITLE_WORDS = 6, 4   # the most words of a title; one this short is left as it is
_LOOSE_END = frozenset("with and or of for to in on at the a an by from my our your & - re vs".split())
_ASIDE = re.compile(r"\s*[(\[{][^)\]}]*[)\]}]\s*")
_LEAD = re.compile(r"^(?:(?:re|fwd?|fw|invitation|updated invitation|reminder|hold|tentative)\s*:\s*)+", re.I)
_BREAK = re.compile(r"\s+[-–—|/@·•]\s+|:\s+|;\s+|,\s+")
_JOINED = re.compile(r"\s+(?:with|w/|for|about|regarding|re|on|at|and)\s+", re.I)


def _part(hour: int) -> str:
    return "morning" if hour < 12 else "afternoon" if hour < 18 else "evening" if hour < 21 else "night"


def _figures(local: datetime) -> str:
    return f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def _bare(local: datetime) -> str:
    """The hour as one says it when the part of the day is said once for both ends: "one", "one thirty", "noon"."""
    if (local.hour, local.minute) == (12, 0):
        return "noon"
    if (local.hour, local.minute) == (0, 0):
        return "midnight"
    hour = st.number_words(local.hour % 12 or 12)
    return hour if not local.minute else f"{hour} oh {st.number_words(local.minute)}" if local.minute < 10 else f"{hour} {st.number_words(local.minute)}"


def _day(local: datetime, now: datetime, tz: tzinfo) -> str:
    days = (local.date() - now.astimezone(tz).date()).days
    return "today" if days == 0 else "tomorrow" if days == 1 else "yesterday" if days == -1 else f"on {local:%A}" if 1 < days <= 6 else f"on {local:%A} {local.day} {local:%B}"


def format_time(instant: datetime, *, channel: str = VOICE, tz: tzinfo) -> str:
    return _figures(instant.astimezone(tz)) if channel == CHAT else st.say_clock(instant, tz=tz)


def format_moment(instant: datetime, *, channel: str = VOICE, now: datetime, tz: tzinfo) -> str:
    """The day and the time."""
    if channel != CHAT:
        return st.say_moment(instant, now=now, tz=tz)
    local = instant.astimezone(tz)
    return f"{_day(local, now, tz)} at {_figures(local)}"


def format_span(start: datetime, end: datetime, *, channel: str = VOICE, now: datetime, tz: tzinfo) -> str:
    """From when to when, without the day. Aloud the part of the day is said once: "one to four this afternoon", and "in the afternoon" on another day."""
    a, b = start.astimezone(tz), end.astimezone(tz)
    if channel == CHAT:
        return f"{_figures(a)} to {_figures(b)}"
    if _part(a.hour) != _part(b.hour) or "noon" in (_bare(a), _bare(b)) or "midnight" in (_bare(a), _bare(b)):
        return f"{st.say_clock(start, tz=tz)} to {st.say_clock(end, tz=tz)}"
    part = _part(b.hour)
    today = a.date() == now.astimezone(tz).date()
    return f"{_bare(a)} to {_bare(b)} {('tonight' if part == 'night' else f'this {part}') if today else ('at night' if part == 'night' else f'in the {part}')}"


def quarter(instant: datetime, *, up: bool) -> datetime:
    """To the quarter of an hour: the beginning of free time later, its end earlier, so that nothing is promised that is not free."""
    over = instant.minute % QUARTER
    clean = instant.replace(second=0, microsecond=0)
    if not over and not instant.second:
        return clean
    return clean + timedelta(minutes=QUARTER - over) if up else clean - timedelta(minutes=over)


def format_free(start: datetime, end: datetime, *, channel: str = VOICE, now: datetime, tz: tzinfo) -> str:
    """Free time with its day: "from now until 4:00 PM", "tomorrow from 9:00 AM to 12:00 PM" | "from now until four", "tomorrow from nine to noon"."""
    a, b = quarter(start, up=True), quarter(end, up=False)
    if start <= now + BEGUN:
        local = b.astimezone(tz)
        until = _figures(local) if channel == CHAT else _bare(local) if local.date() == now.astimezone(tz).date() else st.say_clock(b, tz=tz)
        return f"from now until {until}"
    return f"{_day(a.astimezone(tz), now, tz)} from {format_span(a, b, channel=channel, now=now, tz=tz)}"


def format_duration(length: timedelta, *, channel: str = VOICE) -> str:
    if channel != CHAT:
        return st.say_duration(length)
    hours, minutes = divmod(int(length.total_seconds()) // 60, 60)
    return " ".join(filter(None, (f"{hours} {form(hours, 'hour')}" if hours else "", f"{minutes} {form(minutes, 'minute')}" if minutes or not hours else "")))


def _cut(words: list[str], most: int) -> str:
    kept = words[:most]
    while len(kept) > 1 and kept[-1].casefold().strip(",:;-") in _LOOSE_END:     # "Design prep with": nothing hangs there
        kept.pop()
    return " ".join(kept).rstrip(",:;-")


def format_title(title: str, *, channel: str = VOICE) -> str:
    """A title in passing. A short one stands as it is. A long one loses what stands in brackets, then what follows its first break (a dash,
    a colon, "with", "for"), and at last every word past the sixth. No sign is added: aloud a sign is read out as a word."""
    whole = " ".join((title or "").split())
    if not whole:
        return NO_TITLE
    if len(whole.split()) <= SHORT_TITLE_WORDS:
        return whole.rstrip(",:;-")
    said = _LEAD.sub("", _ASIDE.sub(" ", whole)).strip() or whole
    for rule in (_BREAK, _JOINED):
        head = rule.split(said, maxsplit=1)[0].strip()
        if len(said.split()) > SHORT_TITLE_WORDS and len(head.split()) >= 2:
            said = head
    return _cut(said.split(), TITLE_WORDS) or NO_TITLE
