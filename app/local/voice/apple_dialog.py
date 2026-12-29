"""This Mac's calendars and Apple Reminders in a voice turn (VOX-TLS-011, VOX-TLS-017).

Rules from end to end, like the reminder dialog whose turn handling it extends: match() takes the
turn, voice/spoken_time.py reads the days and times, the tool runtime checks and records every step,
and app/local/tools/apple.py asks the helper. No model is asked.

    words                                                       tool
    "what's on my calendar today", "... tomorrow",
    "do I have any meetings on Friday", "my schedule this week" apple.calendar_events
    "add dentist to my calendar tomorrow at three",
    "schedule a meeting with Sam on Friday from two to four"    apple.create_calendar_event   ask
    "what's in my Apple Reminders",
    "what is on my reminders list"                              apple.reminders
    "add milk to my Apple Reminders",
    "remind me in Apple Reminders at five to call Sam"          apple.create_reminder         ask

"Remind me" alone, "what reminders do I have" and timers stay with the engine's own store
(reminder_dialog.py). Apple Reminders is used only when it is named, or for "my reminders list". That
last phrase falls back to the engine's own reminders while the helper cannot be reached or has no
permission, so it never answers worse than before.

An event with no length said lasts an hour, and the read-back says so. One with a day and no time is
asked about; "all day" is an answer. A repeating event, or a stretch of time this cannot read, gets a
scripted line and nothing is guessed.

By voice a long answer is told a part at a time (voice/calendar_rest.py), and voice/calendar_words.py takes the "um" and the
wake phrase out of a question before the rules here look at it.

A title comes from outside, so it is spoken only as a title in a sentence of its own, and the gate
judges that sentence like any other. One the gate would refuse is named as something that cannot be
read out, so the entries after it are still heard. No title is logged and no log line says what was asked.

Where the turn router (app/local/turns/router.py) uses it: a question is a local tool
(turns/local_tools.py, through events_asked(), reminders_asked() and answer()). Adding is a dialog, asked
before the reminder dialog except while that one waits for an answer; "my reminders list" is answered there
too, because the reminder dialog would take it.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo

from app.local import cards
from app.local.tools import apple, audit, builtin
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext, ToolOutcome
from app.local.voice import reminder_store as rs
from app.local.voice import spoken_time as st
from app.local.voice.calendar_words import STRETCH, WEEKDAY, plain
from app.local.voice.reminder_dialog import (
    _LEAD,
    DialogReply,
    ReminderDialog,
    _capital,
    _choose,
    _count,
    _heard,
    _iso_utc,
    _norm,
    match_intent,
)

log = logging.getLogger("app.local.voice.apple_dialog")

ROUTE = "apple"
DEFAULT_LENGTH = timedelta(hours=1)
MAX_LENGTH = timedelta(hours=24)
MAX_SPOKEN = 10

# ── scripted lines ──────────────────────────────────────────────────────────

EMPTY_LINE = "There's nothing on your calendar {when}."
NO_TITLE = "something with no title"
UNSAYABLE = "something I can't read out"
AND_MORE = "And {count} more."
AT_LEAST = "at least {count}"
NO_REMINDERS_LINE = "There's nothing open in your Apple Reminders."
RECURRING_LINE = "I can't add anything that repeats yet."
PASSED_LINE = "That time has already passed, so I didn't add it."
NOT_ADDED_LINE = "Okay, I won't add it."
WORDS_REFUSED_LINE = "I can't add anything with those words."
QUESTION_TITLE = "What should I call it?"
QUESTION_DAY = "Which day?"
QUESTION_LENGTH = "I couldn't tell how long that is. What time does it start?"
NO_DUE = "With no due date"

_UNREACHABLE = ("I can't reach your calendar and reminders. The calendar helper isn't running on the"
                " Mac that runs the assistant.")
# What a person is told for each state of the helper. Any other code has the record's own line.
STATE_LINES = {
    apple.ABSENT: _UNREACHABLE,
    apple.UNTRUSTED: _UNREACHABLE,
    apple.NOT_PERMITTED: ("I don't have permission for that yet. Open the VoxScribe Calendar Helper on"
                          " the Mac that runs the assistant, and allow access."),
    apple.NO_DEFAULT_LIST: "There's no default list on that Mac to add it to.",
}
_FALL_BACK = frozenset({apple.ABSENT, apple.UNTRUSTED, apple.NOT_PERMITTED, apple.NOT_THIS_PERSON})

# ── the matcher ─────────────────────────────────────────────────────────────

READ_EVENTS, ADD_EVENT = builtin.APPLE_EVENTS, builtin.APPLE_CREATE_EVENT
READ_REMINDERS, ADD_REMINDER = builtin.APPLE_REMINDERS, builtin.APPLE_CREATE_REMINDER

_I = re.IGNORECASE
_ASKS = re.compile(
    _LEAD + r"(?:(?:so|and)[\s,]+)?(?:what(?:'?s|\s+is|\s+are|\s+do|\s+does|\s+have)?|is\s+there|"
    r"are\s+there|do\s+(?:i|we)\s+have|have\s+(?:i|we)\s+got|anything|show|read|tell\s+me|check|list|"
    r"give\s+me|how(?:'?s|\s+is|\s+does))\b", _I)
_ADDS = re.compile(_LEAD + r"(?P<verb>add|put|create|schedule|book|make|set\s+up|enter)\b\s*", _I)
_MY_CALENDAR = re.compile(
    r"\b(?:my|our)\s+(?:apple\s+)?(?:calendar|schedule|agenda)\b(?!\s+(?:app|helper|invit|link|settings))",
    _I)
_MY_EVENTS = re.compile(
    r"\b(?:meetings?|appointments?|events?)\b.*\b(?:do|have)\s+(?:i|we)\b"
    r"|\b(?:do|have)\s+(?:i|we)\s+(?:have|got)\s+(?:any|a|an)\s+(?:meetings?|appointments?|events?)\b", _I)
_ON_CALENDAR = re.compile(
    r"\s*\b(?:to|on|in|into|onto)\s+(?:my|our|the)\s+(?:apple\s+)?calendar\b", _I)
_NEW_EVENT = re.compile(
    r"^(?:me\s+)?(?:an?\s+|another\s+|new\s+)*(?:[\w-]+[\s-](?:minute|hour)\s+)?(?:all[\s-]day\s+)?"
    r"(?:calendar\s+)?(?:event|appointment|meeting)\b"
    r"(?!\s+(?:notes?|rooms?|minutes|agenda|links?|summary|invit\w*))", _I)
_APPLE_NAMED = re.compile(r"\bapple(?:'?s)?\s+reminders?\b|\breminders?\s+app\b", _I)
_REMINDERS_LIST = re.compile(r"\bmy\s+reminders?\s+list\b", _I)
_IN_APPLE = re.compile(
    r"\s*\b(?:to|on|in|into|onto|with|using)\s+(?:my\s+|the\s+)?"
    r"(?:apple(?:'?s)?\s+reminders?(?:\s+(?:list|app))?|reminders?\s+(?:list|app))\b", _I)
_REMIND_ME = re.compile(_LEAD + r"remind\s+me\b", _I)
# People ask for their days in many ways. What makes it a question about this person's own calendar: a word for what is in one,
# with "my", "upcoming" or "do I have"; a bare "what do I have tomorrow"; or "am I free on Friday".
_PLANS = r"(?:appointments?|meetings?|events?|bookings?|plans)"
_WANTS = re.compile(
    _LEAD + r"(?:(?:so|and|also|now)[\s,]+)*(?:what|when|which|where|who|any|is|are|am|do|does|did|have|got|show|read|list|check|find|get|see|look|say"
    r"|tell\s+(?:me|us|what|which|when)|give\s+(?:me|us|an?|the)|help\s+me|let\s+me|(?:can|could|may)\s+(?:i|we)\s+(?:have|get|see|hear|know)"
    r"|i\s+(?:want|need|would\s+like)|i'd\s+like|how\s+(?:busy|full|many|is|does|do\s+my))\b", _I)
# Being taken through something: "walk me through", "run over", "fill me in on", "update me on". Of the past it is another question
# ("walk me through my last meeting").
_THROUGH = re.compile(
    _LEAD + r"(?:let'?s\s+|let\s+us\s+)?(?:(?:\w+\s+(?:me|us)|go|run|walk|talk|look|read)\s+(?:back\s+)?(?:through|over)"
    r"|(?:fill|catch|bring)\s+(?:me|us)\s+(?:in|up(?:\s+to\s+(?:date|speed))?)\s+on|(?:brief|update|inform)\s+(?:me|us)\s+(?:on|about|of))\b", _I)
_PAST = re.compile(r"\b(?:last|past|previous|yesterday'?s?|earlier|ago)\b", _I)
# To be told what is there is one thing, to have it changed or planned another.
_CHANGES = re.compile(
    r"\b(?:(?:cancel|mov|delet|remov|reschedul|chang|rearrang|postpon|organi[sz]|manag|fix)(?:e|l?ing)?|clear(?:ing)?\s+(?:my|our|the)"
    r"|plan|planning|scheduling|set(?:ting)?\s+up)\b", _I)
_OWN_PLANS = re.compile(
    rf"\b(?:my|our)\s+(?:[\w'-]+\s+){{0,3}}?{_PLANS}\b|\b(?:upcoming|coming)\s+{_PLANS}\b|\b{_PLANS}\s+(?:do|have|are)\s+(?:i|we)\b"
    rf"|\b{_PLANS}\s+(?:i|we)\s+(?:have|got)\b|\b(?:appointments|meetings)\s+are\s+there\b|\b(?:i|we)\s+(?:have|got)\s+(?:any\s+)?(?:[\w'-]+\s+)?{_PLANS}\b"
    rf"|\bany\s+(?:[\w'-]+\s+)?(?:appointments?|meetings?)\b|\b(?:in|on)\s+(?:my\s+|the\s+)?calendar\b"
    rf"|\b(?:the|upcoming)\s+(?:schedule|agenda|calendar|appointments?|meetings?)\s+(?:(?:for|on|in|of)\s+)?{STRETCH}\s*[?.!]*$"
    rf"|\b(?:(?:this|next)\s+week|today|tomorrow|{WEEKDAY})(?:'?s)?\s+(?:schedule|agenda|calendar|appointments?|meetings?|bookings?|plans)\b", _I)
# The days alone, with no verb: "my appointments for next week", which is also what a pause leaves of a longer question.
_PLANS_ALONE = re.compile(
    _LEAD + rf"(?:and\s+)?(?:(?:(?:my|our)\s+(?:upcoming\s+|coming\s+|next\s+)?|upcoming\s+)(?:schedule|agenda|calendar|{_PLANS})(?:\s+coming\s+up)?\s+(?:(?:for|on|in)\s+)?{STRETCH}"
    rf"|{STRETCH}'?s\s+(?:schedule|agenda|calendar|appointments?|meetings?))(?:[\s,]+please)?\s*[?.!]*$", _I)
_ELSEWHERE = re.compile(rf"\b{_PLANS}\s+(?:in|near|around|at)\s+(?!my\b|our\b|the\s+calendar\b|calendar\b|the\s+(?:morning|afternoon|evening)\b)", _I)
_ARRANGED = r"(?:on|planned|scheduled|booked|lined\s+up|coming\s+up|happening|going\s+on)"
_MY_DAY = re.compile(
    _LEAD + rf"(?:(?:tell|show|remind)\s+(?:me|us)\s+|let\s+me\s+know\s+)?(?:what(?:'?s|\s+is)\s+{_ARRANGED}"
    rf"|what\s+(?:(?:do|have)\s+)?(?:i|we)\s+(?:have|got)(?:\s+{_ARRANGED})?|(?:is\s+there\s+)?anything\s+{_ARRANGED}"
    rf"|(?:do\s+(?:i|we)\s+have|have\s+(?:i|we)\s+got)\s+(?:anything|something)(?:\s+{_ARRANGED})?"
    r"|what\s+am\s+i\s+doing|(?:am|are)\s+(?:i|we)\s+(?:free|busy|available|booked)|how\s+(?:busy|full)\s+(?:am\s+i|is\s+my\s+(?:day|week)))"
    r"\s*(?:for\s+|on\s+)?(?:me\s+)?(?:(?:for|on|in)\s+)?(?:(?:the\s+)?(?:this|next|coming|rest\s+of\s+(?:the|this))\s+)?"
    rf"(?:today|tonight|tomorrow|week|weekend|month|{WEEKDAY}|morning|afternoon|evening|the\s+next\s+few\s+days)?"
    r"(?:\s+(?:morning|afternoon|evening|night))?[\s,]*(?:please)?\s*[?.!]*\s*$", _I)
# The days themselves: "walk me through my week", "what does next week look like".
_MY_WEEK = rf"(?:my\s+(?:day|week|month|{STRETCH})|(?:the\s+)?(?:this|next|coming)\s+(?:week|month))"
_DAYS_ALONE = re.compile(
    _LEAD + rf"(?:\w+\s+(?:me|us)\s+(?:through|over)\s+(?:{_MY_WEEK}|{STRETCH})"
    rf"|(?:what|how)(?:'?s|\s+(?:does|do|is))\s+{_MY_WEEK}\s+(?:look(?:ing)?(?:\s+like)?))(?:[\s,]+please)?\s*[?.!]*$", _I)
_MY_DAY_NEEDS = re.compile(r"\b(?:today|tonight|tomorrow|week|weekend|month|\w+day|morning|afternoon|evening|days)\b", _I)
# "Remind me of my appointments next week" asks what they are. "Remind me about the meeting at nine" sets a reminder.
_REMINDED = re.compile(_LEAD + r"remind\s+(?:me|us)\b(?!\s+to\b)", _I)
# The moment to be reminded at comes first: "remind me on Monday about my appointments", "remind me next week to ...".
_LATER = re.compile(rf"\bremind\s+(?:me|us)\s+(?:on\s+)?{STRETCH}\b(?!'?s\b|\s+(?:schedule|agenda|calendar|{_PLANS})\b)|\bto\s+(?!(?:me|us|you)\b)[a-z]+", _I)
_SETS_A_TIME = re.compile(r"\bat\s+(?:noon|midnight|\w+(?:\s+(?:thirty|fifteen|o'?clock))?\b)|\bin\s+(?:an?|\d+|\w+)\s+(?:minutes?|hours?)\b|\b(?:every|before|after|during|until)\b", _I)
_ONE_PLAN = re.compile(r"(?<!coming )\b(?:appointment|meeting|event|booking)\b", _I)
_AHEAD = re.compile(r"\b(?:upcoming|coming\s+up|coming\s+week|ahead|next\s+(?:few|couple\s+of|seven|7)\s+days|next\s+(?:appointment|meeting|event)s?|soon)\b", _I)
_MONTH = re.compile(r"\b(?P<which>this|next)\s+month\b", _I)
_ANOTHER_SERVICE = re.compile(r"\b(?:google|gmail|outlook)\b", _I)


@dataclass(frozen=True)
class Request:
    """What a turn asks of this Mac's calendars. `named` is false when "my reminders list" was all
    that pointed at Apple Reminders."""

    tool: str
    named: bool = True


def match(text: str) -> Request | None:
    """Which of the four a turn is, or None. Pure."""
    if not text or not text.strip() or _ANOTHER_SERVICE.search(text):
        return None
    named, listed = bool(_APPLE_NAMED.search(text)), bool(_REMINDERS_LIST.search(text))
    adds = _ADDS.match(text)
    if named or listed:
        if adds or (named and _REMIND_ME.match(text)):
            return Request(ADD_REMINDER, named)
        return Request(READ_REMINDERS, named) if _ASKS.match(text) else None
    if adds:
        rest = text[adds.end():]
        return Request(ADD_EVENT) if _ON_CALENDAR.search(rest) or _NEW_EVENT.match(rest) else None
    text = plain(text)
    if _ASKS.match(text) and not _CHANGES.search(text) and (_MY_CALENDAR.search(text) or _MY_EVENTS.search(text)):
        return Request(READ_EVENTS)
    if reminded_of(text) or asks_for_plans(text):
        return Request(READ_EVENTS)
    return None


def asks_for_plans(text: str) -> bool:
    """A question about the person's own days, however it is put. `text` is plain()."""
    if (_MY_DAY.match(text) and _MY_DAY_NEEDS.search(text)) or _DAYS_ALONE.match(text) or _PLANS_ALONE.match(text):
        return True
    asks = _WANTS.match(text) or (_THROUGH.match(text) and not _PAST.search(text))
    return bool(asks and (_OWN_PLANS.search(text) or _MY_CALENDAR.search(text)) and not _ELSEWHERE.search(text) and not _CHANGES.search(text))


def reminded_of(text: str) -> bool:
    """"Remind me of my appointments next week": to be told, and not to be reminded later. One appointment, or a time to be
    reminded at, is a reminder to set."""
    text = plain(text)
    if not _REMINDED.match(text) or _SETS_A_TIME.search(text) or _LATER.search(text):
        return False
    asked = re.search(r"\bremind\s+(?:me|us)\s+(?:what|when|which|if|whether)\b", text, _I) is not None
    if _MY_CALENDAR.search(text):
        return asked or _ONE_PLAN.search(text) is None
    return _OWN_PLANS.search(text) is not None and (asked or _ONE_PLAN.search(re.sub(r"\b(?:appointments|meetings|events|bookings)\b", "", text)) is None)


# ── days and times, on top of spoken_time ───────────────────────────────────

_BARE_WEEKDAY = re.compile(rf"(?<!\bon )(?<!\bthis )(?<!\bnext )\b({WEEKDAY})\b", _I)
_FOR_DAY = re.compile(rf"\bfor\s+(?=(?:on\s+|this\s+|next\s+)?(?:{WEEKDAY}|today|tonight|tomorrow|week)\b)", _I)
_ALL_DAY = re.compile(r"\s*\b(?:for\s+)?(?:the\s+)?(?:an?\s+)?(?:all|whole|full)[\s-]day\b", _I)
# Stretches of time that no rule here reads. Today is never answered in their place.
_OTHER_STRETCH = re.compile(
    r"\b(?:yesterday|last|past|previous|ago|months?|years?|january|february|march|april|may|june|july"
    r"|august|september|october|november|december|\d+(?:st|nd|rd|th)|quarter|weeks|days|following\s+week|week\s+after)\b", _I)
_HOUR = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2}(?:[:.]\d{2})?)"
_MERIDIEM = r"(?:\s*(?:[ap]\.?\s?m\b\.?|o'?\s?clock))"
_CLOCK = (rf"(?:noon|midday|midnight|(?:half|quarter)\s+past\s+{_HOUR}|quarter\s+to\s+{_HOUR}"
          rf"|{_HOUR}(?:[\s-](?:thirty|fifteen|forty[\s-]five))?){_MERIDIEM}?")
_FROM_TO = re.compile(rf"\bfrom\s+(?P<start>{_CLOCK})\s+(?:to|until|till)\s+(?P<end>{_CLOCK})(?!\w)", _I)
_BETWEEN = re.compile(rf"\b(?:between\s+(?P<start>{_CLOCK})\s+and|from\s+(?P<start2>{_CLOCK})\s*[-–])\s*(?P<end>{_CLOCK})(?!\w)", _I)
# "7 to 9", "9:30-11", "7pm until 9pm": two times with nothing before them that says so.
_BARE_RANGE = re.compile(rf"(?<![\w:.,])(?P<at>at\s+)?(?P<start>{_CLOCK})\s*(?P<by>\bto\b|\btill?\b|\buntil\b|[-–])\s*(?P<end>{_CLOCK})(?![\w:])"
                         r"(?!\s+(?:people|persons|guests|kids|children|friends|colleagues|minutes?|hours?|days|weeks|months|times|pages|items|miles|km|kilometers|kilometres|dollars|percent)\b)", _I)
_MINUTES_BEFORE = {"5", "10", "20", "25"}           # what people say before "to nine" and mean minutes. Nobody says "seven to nine" for it
_MINUTES_IN_WORDS = {"five", "ten"}
_SAYS_WHICH_HALF = re.compile(r"[ap]\.?\s?m\b|noon|midday|midnight", _I)


def _plain_days(text: str) -> str:
    """"for Friday" and "Friday" as "on Friday", the form the parser reads."""
    return _BARE_WEEKDAY.sub(r"on \1", _FOR_DAY.sub("", text))


_WHOSE_DAYS = re.compile(rf"\b({STRETCH})'?s\b", _I)
_MY_STRETCH = re.compile(r"\bmy\s+(?=(?:week|weekend|month)\b)", _I)


def question_range(text: str, *, now: datetime, tz: tzinfo) -> st.DayRange | None:
    """The days a question is about; today when it names none; None when it names a stretch that
    cannot be read."""
    text = _MY_STRETCH.sub("this ", _WHOSE_DAYS.sub(r"\1", plain(text)))
    found = st.parse_day_range(_plain_days(text), now=now, tz=tz)
    if found is None and (month := _MONTH.search(text)):
        return _a_month(month["which"].lower(), now, tz)
    if found is None and _AHEAD.search(text):
        start = now.astimezone(tz)
        return st.DayRange(start, start + timedelta(days=7), "in the next seven days", (0, 0))
    if found is None and not _OTHER_STRETCH.search(text):
        found = st.parse_day_range("today", now=now, tz=tz)
    return found


def _a_month(which: str, now: datetime, tz: tzinfo) -> st.DayRange:
    """What is left of this month, or the whole next one."""
    here = now.astimezone(tz)
    after = (here.replace(day=1, hour=0, minute=0, second=0, microsecond=0) + timedelta(days=32)).replace(day=1)
    if which == "this":
        return st.DayRange(here, after, "this month", (0, 0))
    return st.DayRange(after, (after + timedelta(days=32)).replace(day=1), "next month", (0, 0))


@dataclass(frozen=True)
class Draft:
    """What to add, as far as it is known. A time or, for an event, whole days."""

    tool: str
    title: str = ""
    value: st.SpokenTime | None = None
    length: timedelta | None = None
    until: str | None = None                   # "from two to four": the end, as it was said
    days: tuple[date, date] | None = None      # all day: the first, and the day after the last
    day_words: str = ""                        # the day said with no time, for the answer to come


@dataclass(frozen=True)
class Parsed:
    draft: Draft
    need: str | None = None                    # time | choice | day | title, or None: complete
    question: str = ""
    reason: str = ""                           # for the audit row


_LEFT_AT_END = re.compile(r"[\s,]+(?:for|on|at|from|to|and|in|with)$", _I)
_CALLED = re.compile(r"^(?:calendar\s+)?(?:event|entry|appointment|meeting|reminder|item)\s+"
                     r"(?:called|named|titled)\s+(?=\S)", _I)
_ABOUT = re.compile(r"^(?:(?:calendar\s+)?(?:event|entry)|(?:apple\s+)?reminder)\s+(?:for|about|to)\s+(?=\S)", _I)
_GENERIC = re.compile(r"^(?:calendar\s+)?(?:event|entry|appointment|meeting|(?:apple\s+)?reminder"
                      r"|something|it|this|that)?$", _I)


def title_of(rest: str) -> str:
    """What to call it: the words left once the verb, the time and the calendar are gone."""
    said = re.sub(r"\s+", " ", rest).strip(" ,.!?")
    said = re.sub(r"[\s,]*\bplease$", "", said, flags=_I)
    said = re.sub(r"^(?:(?:me|an?|the|my|another|new)\s+)+", "", said, flags=_I)
    while (cut := _LEFT_AT_END.sub("", said)) != said:
        said = cut
    said = _ABOUT.sub("", _CALLED.sub("", said)).strip(" ,.!?\"'")
    return "" if _GENERIC.match(said) else _capital(said[:builtin.MAX_SUBJECT].strip())


def _two_times(rest: str, now: datetime, tz: tzinfo) -> tuple[str, str, str] | str | None:
    """(the start, the end, the rest without both) when it names two times; a question when "10 to 12" can be two hours or ten minutes before one; None: it names no two."""
    m = _FROM_TO.search(rest) or _BETWEEN.search(rest)
    if m:
        start = m["start"] or m.groupdict().get("start2")
        left = f"{rest[:m.start()]} {rest[m.end():]}"
        # An answer to the question below repeats the two times that stood there before.
        again = _BARE_RANGE.search(left)
        return start, m["end"], f"{left[:again.start()]} {left[again.end():]}" if again and (again["start"], again["end"]) == (start, m["end"]) else left
    m = _BARE_RANGE.search(rest)
    if m is None or m["by"].lower() == "to" and re.fullmatch(r"(?:half|quarter)\b.*", m["start"], _I):
        return None
    if st.parse_when(f"{rest[:m.start()]} {rest[m.end():]}", now=now, tz=tz).ok:
        return None                         # "Sprint 7 to 9 on Friday at 2 pm": the time is said already, and these are a part of the name
    said = m["start"].lower()
    if m["by"].lower() in ("to", "till", "til"):
        if said in _MINUTES_IN_WORDS or m["at"] and said in _MINUTES_BEFORE:
            return None                     # "at ten to nine" is a time
        if said in _MINUTES_BEFORE:
            return f"Do you mean from {m['start']} to {m['end']}, or {m['start']} minutes to {m['end']}?"
    return m["start"], m["end"], f"{rest[:m.start()]} {rest[m.end():]}"


def parse_event(text: str, *, now: datetime, tz: tzinfo) -> Parsed:
    rest = _plain_days(_ON_CALENDAR.sub("", _ADDS.sub("", text, count=1)))
    draft = Draft(ADD_EVENT)
    if _ALL_DAY.search(rest):
        rest = _ALL_DAY.sub("", rest)
        found = st.parse_day_range(rest, now=now, tz=tz)
        if found is None:
            return Parsed(replace(draft, title=title_of(rest)), "day", QUESTION_DAY, "time:no_day")
        named = rest[:found.span[0]] + rest[found.span[1]:]
        return _titled(replace(draft, title=title_of(named), days=_whole_days(found, tz)))
    two = _two_times(rest, now, tz)
    if isinstance(two, str):
        m = _BARE_RANGE.search(rest)
        left = f"{rest[:m.start()]} {rest[m.end():]}"
        day = st.parse_day_range(left, now=now, tz=tz)
        return Parsed(replace(draft, title=title_of(st.parse_when(left, now=now, tz=tz).remainder), day_words=left[slice(*day.span)] if day else ""), "time", two, "time:range_or_minutes")
    if two:
        start, end, left = two
        draft, rest = replace(draft, until=end), _with_start(left, start)
    else:
        length = st.parse_duration(rest, now=now, tz=tz)
        if length.ok and not rest[slice(*length.span)].lower().startswith("in "):
            draft, rest = replace(draft, length=length.value.duration), length.remainder
    return _timed(draft, rest, now=now, tz=tz)


def _with_start(left: str, start: str) -> str:
    """The time where the parser finds it together with "in the evening": before those words, and else at the end."""
    m = re.search(r"\b(?:in the|at) (?:morning|afternoon|evening|night)\b", left, _I)
    return f"{left[:m.start()]}at {start} {left[m.start():]}" if m else f"{left.rstrip(' .!?')} at {start}"


def parse_reminder(text: str, *, now: datetime, tz: tzinfo) -> Parsed:
    rest = _plain_days(_IN_APPLE.sub("", text))
    if _REMIND_ME.match(rest):
        parsed = st.parse_when(rest, now=now, tz=tz)
        title = st.reminder_subject(parsed.remainder).text
        return _timed(Draft(ADD_REMINDER, title=_capital(title)), rest, now=now, tz=tz, title=False)
    return _timed(Draft(ADD_REMINDER), _ADDS.sub("", rest, count=1), now=now, tz=tz)


def _timed(draft: Draft, rest: str, *, now: datetime, tz: tzinfo, title: bool = True) -> Parsed:
    """The time in `rest`, and the title from what is left of it."""
    parsed = st.parse_when(rest, now=now, tz=tz)
    if title:
        draft = replace(draft, title=title_of(parsed.remainder))
    if parsed.ok:
        return _with_time(draft, parsed)
    if draft.tool == ADD_REMINDER and not parsed.spans:
        return _titled(draft)                              # a list entry needs no time
    if parsed.refusal is st.Refusal.NO_TIME_OF_DAY:
        draft = replace(draft, day_words=rest[slice(*parsed.span)])
    return Parsed(draft, "time", parsed.question, f"time:{parsed.refusal.value}")


def _with_time(draft: Draft, parsed: st.TimeParse) -> Parsed:
    value = parsed.value
    if value.alternatives and draft.until:
        # "from eleven to one pm": the half of the day that the end leaves the shorter way to.
        lengths = [length_from(o, draft.until) for o in (value, *value.alternatives)]
        if _SAYS_WHICH_HALF.search(draft.until) and None not in lengths and len(set(lengths)) > 1:
            value = (value, *value.alternatives)[lengths.index(min(lengths))]
            return _titled(replace(draft, value=value))
    draft = replace(draft, value=value)
    if value.alternatives:
        return Parsed(draft, "choice", parsed.question, "time:ambiguous")
    return _titled(draft)


def _titled(draft: Draft) -> Parsed:
    if not draft.title:
        return Parsed(draft, "title", QUESTION_TITLE, "title:missing")
    return Parsed(draft)


def _once(items: Sequence) -> list:
    """An appointment that stands in two calendars, with the same title and times, is one appointment."""
    kept = {}
    for n, i in enumerate(items):
        kept.setdefault((i.title.casefold(), i.start, i.end) if isinstance(i, apple.Event) else n, i)
    return list(kept.values())


def _whole_days(found: st.DayRange, tz: tzinfo) -> tuple[date, date]:
    last = (found.end.astimezone(tz) - timedelta(microseconds=1)).date()
    first = found.start.astimezone(tz).date()
    if found.end - found.start < timedelta(hours=20):       # "tonight", "tomorrow morning"
        last = first
    return first, last + timedelta(days=1)


def length_from(start: st.SpokenTime, until: str) -> timedelta | None:
    """From a start to the first time after it that the clock shows `until`."""
    end = st.parse_when(f"at {until}", now=start.instant, tz=start.tz)
    if not end.ok:
        return None
    return end.value.instant.astimezone(UTC) - start.instant.astimezone(UTC)


# ── saying it ───────────────────────────────────────────────────────────────


def _say_day(day: date, now: datetime, tz: tzinfo) -> str:
    """"tomorrow", "on Friday the twenty-first": the day alone, in the read-back's words."""
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=tz)
    return st.say_moment(noon, now=now, tz=tz).removesuffix(" at noon")


def _say_days(first: date, after: date, now: datetime, tz: tzinfo) -> str:
    last = after - timedelta(days=1)
    said = _say_day(first, now, tz)
    if last <= first:
        return said
    return f"{said} through {_say_day(last, now, tz).removeprefix('on ')}"


def say_events(events: Sequence[apple.Event], asked: st.DayRange, *, more: bool, now: datetime,
               tz: tzinfo) -> tuple[str, ...]:
    """The count, then the events in time order, one sentence each."""
    if not events:
        return (EMPTY_LINE.format(when=asked.words),)
    count = _count(len(events), "event")
    lines = [apple.EVENTS_INTRO.format(count=AT_LEAST.format(count=count) if more else count,
                                 when=asked.words)]
    one_day = _whole_days(asked, tz)[1] - _whole_days(asked, tz)[0] == timedelta(days=1)
    lines += [_say_event(e, asked, one_day, now, tz) for e in events[:MAX_SPOKEN]]
    return tuple(lines + _and_more(len(events)))


def _say_event(event: apple.Event, asked: st.DayRange, one_day: bool, now: datetime,
               tz: tzinfo) -> str:
    title = event.title or NO_TITLE
    first, after = _whole_days(asked, tz)
    if event.all_day:
        if one_day:
            return f"All day, {title}."
        return f"All day {_say_days(max(event.start, first), min(event.end, after), now, tz)}, {title}."
    if event.start < asked.start:                            # it began before the days asked about
        if event.end >= asked.end:
            return f"All through, {title}."
        until = (st.say_clock(event.end, tz=tz) if one_day else st.say_moment(event.end, now=now, tz=tz))
        return f"Until {until}, {title}."
    when = f"at {st.say_clock(event.start, tz=tz)}" if one_day else st.say_moment(event.start, now=now, tz=tz)
    return f"{_capital(when)}, {title}."


def say_reminders(items: Sequence[apple.Reminder], *, more: bool, now: datetime,
                  tz: tzinfo) -> tuple[str, ...]:
    if not items:
        return (NO_REMINDERS_LINE,)
    count = _count(len(items), "reminder")
    lines = [apple.REMINDERS_INTRO.format(count=AT_LEAST.format(count=count) if more else count)]
    for item in items[:MAX_SPOKEN]:
        title, due = item.title or NO_TITLE, item.due
        if due is None:
            lines.append(f"{_capital(title)}.")
        elif _overdue(item, now, tz):
            lines.append(f"Overdue, {title}.")
        elif isinstance(due, datetime):
            lines.append(f"{_capital(st.say_moment(due, now=now, tz=tz))}, {title}.")
        else:
            lines.append(f"{_capital(_say_day(due, now, tz))}, {title}.")
    return tuple(lines + _and_more(len(items)))


def _overdue(item: apple.Reminder, now: datetime, tz: tzinfo) -> bool:
    if item.due is None:
        return False
    return item.due < now if isinstance(item.due, datetime) else item.due < now.astimezone(tz).date()


def _and_more(total: int) -> list[str]:
    left = total - MAX_SPOKEN
    return [AND_MORE.format(count=st.number_words(left))] if left > 0 else []


# ── the dialog ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _ReadBack:
    """A read-back waiting for the next turn."""

    draft: Draft
    args: dict
    ctx: CallContext
    line: str
    asked_at: datetime
    proposal: st.Proposal | None         # for a time, so that "no, four" corrects it


@dataclass(frozen=True)
class _Question:
    parsed: Parsed
    asked_at: datetime


@dataclass
class AppleDialog(ReminderDialog):
    """The turn handling, the clock, the zone and the gate are the reminder dialog's."""

    store: object | None = None          # the entries are the Mac's; the engine keeps none

    async def session_closed(self, session_id: str) -> None:
        pending = self._pending.pop(session_id, None)
        if isinstance(pending, _ReadBack):
            await self._decline(pending, "session_ended")

    async def _decline(self, pending: _ReadBack, reason: str) -> None:
        await tool_runtime.decline(self.app, pending.draft.tool, pending.args, pending.ctx, reason)

    def _reply(self, *sentences: str) -> DialogReply:
        return DialogReply(sentences, route=ROUTE)

    async def _fresh(self, text: str, ctx: CallContext) -> DialogReply | None:
        wanted = match(text)
        if wanted is None:
            return None
        log.info("apple dialog: tool=%s session_id=%s", wanted.tool, ctx.session_id)
        if wanted.tool == READ_REMINDERS and not wanted.named:
            return await self._my_reminders_list(text, ctx)
        if wanted.tool in (READ_EVENTS, READ_REMINDERS):
            return None                                 # a local tool's question
        refused = await tool_runtime.preflight(self.app, wanted.tool, ctx)
        if refused is None and not apple.allowed(self.app):
            refused = await tool_runtime.record(self.app, wanted.tool, ctx, status=audit.REFUSED,
                                                reason=apple.NOT_THIS_PERSON)
            refused = replace(refused, line=refused.spec.templates["refused"])
        if refused is not None:
            return self._reply(refused.line)
        now, tz = self.now(), rs.zone(self.zone_name())
        if st.is_recurring(text):
            await self._invalid(wanted.tool, ctx, "time:recurring")
            return self._reply(RECURRING_LINE)
        # Nothing is read back that the helper could not then add.
        problem = await apple.problem(self.app, "calendar" if wanted.tool == ADD_EVENT else "reminders")
        if problem is not None:
            refused = await tool_runtime.record(self.app, wanted.tool, ctx, status=audit.REFUSED,
                                                reason=problem)
            return self._reply(STATE_LINES.get(problem, refused.spec.templates["failure"]))
        parse = parse_event if wanted.tool == ADD_EVENT else parse_reminder
        return await self._next(parse(text, now=now, tz=tz), text, ctx, now, tz)

    async def _invalid(self, tool: str, ctx: CallContext, reason: str) -> None:
        await tool_runtime.record(self.app, tool, ctx, status=audit.INVALID_ARGS, reason=reason)

    # ── reading ──

    def _sayable(self, items: Sequence) -> list:
        """The items that can be said or shown, each once, with a neutral name for any whose title the gate would refuse."""
        items = _once(items)
        return [i if n >= cards.MOST or self.speakable(f"At noon, {i.title}.") else replace(i, title=UNSAYABLE)
                for n, i in enumerate(items)]

    def _name(self, name: str) -> str | None:
        """A calendar's or a list's name for a card. It comes from outside too."""
        return name if name and self.speakable(f"At noon, {name}.") else None

    async def _call(self, tool: str, args: dict, ctx: CallContext, key: str | None = None) -> ToolOutcome:
        return await tool_runtime.call(self.app, tool, args, ctx, apple.executor(self.app, tool, key=key))

    @staticmethod
    def _line(outcome: ToolOutcome) -> str:
        return STATE_LINES.get(outcome.error_code or "", outcome.line)

    def answer(self, text: str, outcome: ToolOutcome) -> list[str]:
        """What to say to a question once the tool has run."""
        if not outcome.executed:
            return [self._line(outcome)]
        now, tz, more = self.now(), rs.zone(self.zone_name()), outcome.result["more"]
        items = self._sayable(outcome.items)
        cards.show(self.card(outcome, items))
        if outcome.tool == READ_REMINDERS:
            return list(say_reminders(items, more=more, now=now, tz=tz))
        return list(say_events(items, question_range(text, now=now, tz=tz), more=more, now=now, tz=tz))

    def card(self, outcome: ToolOutcome, items: Sequence | None = None) -> cards.Agenda | cards.Checklist:
        """What was read, for a screen. `items` when their titles have been through the gate already."""
        items = self._sayable(outcome.items) if items is None else items
        now, tz = self.now(), rs.zone(self.zone_name())
        shown, more = items[:cards.MOST], outcome.result["more"] or len(items) > cards.MOST
        if outcome.tool == READ_REMINDERS:
            return cards.Checklist(timeZone=self.zone_name(), more=more, items=[
                cards.ChecklistItem(title=i.title or NO_TITLE, due=i.due, overdue=_overdue(i, now, tz), list=self._name(i.list))
                for i in shown])
        return cards.Agenda(timeZone=self.zone_name(), more=more, items=[
            cards.AgendaItem(title=i.title or NO_TITLE, start=i.start, end=i.end, allDay=i.all_day, calendar=self._name(i.calendar))
            for i in shown])

    async def _my_reminders_list(self, text: str, ctx: CallContext) -> DialogReply | None:
        """Apple Reminders when it can be read; else None, and the engine's own reminders answer."""
        if READ_REMINDERS not in {s.name for s in await tool_runtime.offered(self.app)}:
            return None
        outcome = await self._call(READ_REMINDERS, {}, ctx)
        if outcome.error_code in _FALL_BACK:
            return None
        return self._reply(*self.answer(text, outcome))

    # ── adding ──

    async def _next(self, parsed: Parsed, text: str, ctx: CallContext, now: datetime,
                    tz: tzinfo) -> DialogReply:
        """Ask the one thing that is missing, or read back."""
        if parsed.need is None:
            return await self._read_back(parsed.draft, text, ctx, now, tz)
        await self._invalid(parsed.draft.tool, ctx, parsed.reason)
        self._pending[ctx.session_id] = _Question(parsed, now)
        return self._reply(parsed.question)

    def _args(self, draft: Draft, now: datetime, tz: tzinfo) -> dict | None:
        """The checked arguments. None when the end cannot be told from the start."""
        args = {"title": draft.title, "time_zone": self.zone_name()}
        if draft.days is not None:
            first, after = draft.days
            return {**args, "start": first.isoformat(), "end": after.isoformat(),
                    "when": f"{_capital(_say_days(first, after, now, tz))}, all day"}
        when = _capital(st.say_when(draft.value)) if draft.value is not None else NO_DUE
        if draft.tool == ADD_REMINDER:
            due = {"due": _iso_utc(draft.value.instant)} if draft.value is not None else {}
            return {**args, **due, "when": when}
        length = length_from(draft.value, draft.until) if draft.until else draft.length or DEFAULT_LENGTH
        if length is None or not timedelta(0) < length <= MAX_LENGTH:
            return None
        start = draft.value.instant.astimezone(UTC)
        return {**args, "start": _iso_utc(start), "end": _iso_utc(start + length),
                "when": f"{when}, for {st.say_duration(length)}"}

    async def _read_back(self, draft: Draft, user_text: str, ctx: CallContext, now: datetime,
                         tz: tzinfo) -> DialogReply:
        args = self._args(draft, now, tz)
        if args is None:
            return await self._next(Parsed(replace(draft, value=None, until=None), "time", QUESTION_LENGTH,
                                           "time:length"), user_text, ctx, now, tz)
        spec = tool_runtime.tool_registry(self.app).get(draft.tool)
        # As in the reminder dialog: words the gate would refuse are never offered.
        if not self.speakable(spec.render("readback", args), user_text):
            await tool_runtime.record(self.app, draft.tool, ctx, status=audit.REFUSED,
                                      reason="gate_refused", args=args)
            return self._reply(WORDS_REFUSED_LINE)
        outcome = await tool_runtime.propose(self.app, draft.tool, args, ctx)
        if outcome.status != audit.PROPOSED:
            return self._reply(outcome.line)
        proposal = (st.propose(draft.value, st.Subject(draft.title), at=now)
                    if draft.value is not None else None)
        self._pending[ctx.session_id] = _ReadBack(draft, args, ctx, outcome.line, now, proposal)
        return self._reply(outcome.line)

    async def _resume(self, pending, text: str, ctx: CallContext, history,
                      waited: timedelta | None) -> DialogReply | None:
        now, tz = self.now(), rs.zone(self.zone_name())
        if isinstance(pending, _Question):
            return await self._answer(pending, text, ctx, waited, now, tz)
        if not _heard(history, pending.line):
            await self._decline(pending, "readback_unheard")
            return None
        kind, more, corrected = self._reading(pending, text, now, waited)
        if kind is st.ReplyKind.YES:
            return await self._add(pending, ctx, now)
        if corrected is not None and corrected.state is st.ConfirmState.PENDING:
            await self._decline(pending, "corrected")
            draft = replace(pending.draft, value=corrected.when)
            return await self._read_back(draft, text, ctx, now, tz)
        await self._decline(pending, {st.ReplyKind.CORRECTION: "correction_refused"}.get(kind, kind.value))
        if kind is st.ReplyKind.CORRECTION and corrected.question:
            parsed = Parsed(replace(pending.draft, value=None), "time", corrected.question)
            self._pending[ctx.session_id] = _Question(parsed, now)
            return self._reply(corrected.question)
        return self._reply(NOT_ADDED_LINE) if kind is st.ReplyKind.NO and not more else None

    @staticmethod
    def _reading(pending: _ReadBack, text: str, now: datetime, waited: timedelta | None
                 ) -> tuple[st.ReplyKind, bool, st.Proposal | None]:
        """(what the answer is, whether it says more than that, the proposal after it)."""
        if pending.proposal is not None:
            out = st.reply(pending.proposal, text, at=now, waited=waited)
            return out.last_reply, out.answer_normally, out
        if (waited if waited is not None else now - pending.asked_at) > st.READBACK_WINDOW:
            return st.ReplyKind.SILENCE, True, None
        return *st.classify_reply(text), None

    async def _add(self, pending: _ReadBack, ctx: CallContext, now: datetime) -> DialogReply:
        value = pending.draft.value
        if value is not None and value.instant <= now:
            await self._decline(pending, "passed")
            return self._reply(PASSED_LINE)
        yes = CallContext(session_id=ctx.session_id, turn_id=ctx.turn_id, confirm_turn_id=ctx.turn_id)
        key = apple.write_key(ctx.session_id, pending.ctx.turn_id, pending.line)
        return self._reply(self._line(await self._call(pending.draft.tool, pending.args, yes, key)))

    async def _answer(self, pending: _Question, text: str, ctx: CallContext, waited, now: datetime,
                      tz: tzinfo) -> DialogReply | None:
        """The answer to a question, or None when the turn is about something else."""
        if (waited if waited is not None else now - pending.asked_at) > st.READBACK_WINDOW:
            return None
        draft, need = pending.parsed.draft, pending.parsed.need
        kind, more = st.classify_reply(text)
        if kind is st.ReplyKind.NO:
            return self._reply(NOT_ADDED_LINE) if not more else None
        if match(text) is not None or match_intent(text) is not None:
            return None                                     # a new request, not an answer
        parsed = None
        if need == "title":
            if kind is st.ReplyKind.YES or _ASKS.match(text) or len(_norm(text).split()) > 12:
                return None
            parsed = _titled(replace(draft, title=title_of(re.sub(r"^\s*(?:call\s+it|it'?s)\s+", "", text, flags=_I))))
            if parsed.need:
                return None
        elif need == "choice":
            chosen = _choose(draft.value, text, now)
            parsed = _titled(replace(draft, value=chosen)) if chosen is not None else None
        elif need == "day" or (_ALL_DAY.search(text) and draft.tool == ADD_EVENT):
            found = st.parse_day_range(_plain_days(f"{text} {draft.day_words}"), now=now, tz=tz)
            parsed = _titled(replace(draft, days=_whole_days(found, tz))) if found is not None else None
        elif draft.tool == ADD_EVENT and isinstance(two := _two_times(text, now, tz), tuple):
            heard = st.parse_when(_plain_days(f"{_with_start(two[2], two[0])} {draft.day_words}"), now=now, tz=tz)
            parsed = _with_time(replace(draft, until=two[1]), heard) if heard.ok else None
        elif len(_norm(text).split()) <= 8:
            for words in (f"{text} {draft.day_words}", f"at {text} {draft.day_words}", text, f"at {text}"):
                heard = st.parse_when(_plain_days(words), now=now, tz=tz)
                if heard.ok:
                    parsed = _with_time(draft, heard)
                    break
        return await self._next(parsed, text, ctx, now, tz) if parsed is not None else None


# ── the questions, for turns/local_tools.py ─────────────────────────────────


def events_asked(app, text: str) -> dict | None:
    """The arguments of apple.calendar_events when that is what the words ask. A stretch of time that
    cannot be read gives none, so the call is refused with a line that says what can be asked."""
    if match(text) != Request(READ_EVENTS):
        return None
    dialog = AppleDialog(app)
    asked = question_range(text, now=dialog.now(), tz=rs.zone(dialog.zone_name()))
    return {} if asked is None else {"start": _iso_utc(asked.start), "end": _iso_utc(asked.end)}


def reminded(app, text: str) -> dict | None:
    """events_asked() for "remind me of my appointments", which has to be asked before the reminders are."""
    return events_asked(app, text) if reminded_of(text) else None


def reminders_asked(_app, text: str) -> dict | None:
    return {} if match(text) == Request(READ_REMINDERS) else None


def answer(app, text: str, outcome: ToolOutcome) -> list[str]:
    return AppleDialog(app).answer(text, outcome)


def card_of(app, outcome: ToolOutcome) -> cards.Agenda | cards.Checklist:
    """The entries of a call that ran, for a page that shows them (tool_pages/apple.py)."""
    return AppleDialog(app).card(outcome)


__all__ = ["AppleDialog", "Request", "answer", "card_of", "events_asked", "match", "parse_event", "parse_reminder",
           "question_range", "reminded", "reminders_asked", "say_events", "say_reminders", "title_of"]
