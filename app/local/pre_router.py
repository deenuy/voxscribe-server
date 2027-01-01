"""Pre-router: answers deterministic queries without an LLM call, or routes to tools.

Patterns handled (case-insensitive, flexible phrasing):

  Clock (no LLM, no tool; here or in a city, and only when nothing else is asked: "what day is the concert" is no question for it):
    - "what day is it" / "what day is today" / "what's today"
    - "what's the date" / "what date is it" / "today's date"
    - "what time is it" / "what's the time"

  Search (tool call required, filler phrase spoken first):
    - weather, news, latest, today's <X>, price of, who won, current <X>, score of

"And tomorrow" / follow-up phrasing is NOT caught here — it goes to the LLM
with history so C1 tests context resolution.

route() returns:
  - ("clock", answer_str)  for clock queries answered from the OS clock
  - ("search", query_str)  for queries that should go to web_search
  - None                   to continue to LLM

Return is a tuple (source, value) | None. Old callers that expected str | None
are updated; use route_clock() for the clock-only path.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

_DATE_PATTERNS = re.compile(
    r"""
    (?:
        (?:what['']?s?\s+(?:the\s+)?date)|       # what's the date, what date
        (?:what\s+date\s+is\s+it)|               # what date is it
        (?:today['']?s?\s+date)|                  # today's date
        (?:what\s+(?:is\s+)?today\s*$)           # what is today / what today, and not "what is today's ..."
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)

_TIME_PATTERNS = re.compile(
    r"""
    (?:
        (?:what(?:'s|\s+is)\s+(?:the\s+)?time)|  # what's the time / what is the time
        (?:what\s+time\s+is\s+it)                 # what time is it
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)

_DAY_PATTERNS = re.compile(
    r"""
    (?:
        (?:what\s+day\s+(?:is\s+it|is\s+today))|  # what day is it / what day is today
        (?:what['']?s?\s+(?:the\s+)?day)           # what's the day / what's today's day
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)


_SEARCH_PATTERNS = re.compile(
    r"""
    (?:
        weather\s+\w|               # "weather in ..."
        (?:latest|current|recent)\s+\w|  # "latest news", "current score"
        (?:today'?s?\s+\w)|         # "today's weather"
        (?:who\s+won)|              # "who won the game"
        (?:price\s+of)|             # "price of gold"
        (?:what'?s?\s+(?:the\s+)?(?:score|news|weather|temperature))|
        (?:how\s+(?:is|are)\s+(?:the\s+)?(?:market|stocks|weather))
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)


_TODAY = re.compile(r"(?:(?:hey |ok(?:ay)? )?(?:vox[, ]+)?)?(?:what(?:'?s| is)? today|(?:what(?:'?s| is)? )?today'?s date)(?: vox| please)*", re.IGNORECASE)
_OF_THEIRS = re.compile(r"\b(?:my|our|your|his|her|their|its|this|that|a|an)\b|'s?\b", re.IGNORECASE)      # "in my calendar", "in Orlo's letter": no place
_MONTHS = "january february march april may june july august september october november december".split()
_MONTH = "(?P<month>" + "|".join(_MONTHS) + ")"
_WEEKDAY_OF = re.compile(rf"what day(?: of the week)? (?:is|was|will|does|did) (?:the )?(?:{_MONTH} (?:the )?(?P<day>\d{{1,2}})(?:st|nd|rd|th)?|(?P<day2>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? {_MONTH.replace('month', 'month2')})"
                         r"(?:,? (?P<year>\d{4}))?(?: (?:be|fall|land)(?: on)?)?$", re.IGNORECASE)


_SPLIT_YEAR = re.compile(rf"\b((?:{'|'.join(_MONTHS)}) (?:the )?\d{{1,2}}(?:st|nd|rd|th)?|\d{{1,2}}(?:st|nd|rd|th)?(?: of)? (?:{'|'.join(_MONTHS)}))\s*[.?!]+\s*((?:1[5-9]|20|21)\d\d)\b", re.IGNORECASE)


def about_the_clock(text: str) -> bool:
    """Whether the words speak of the time, the date or the day. Nothing of such a question is looked up, whatever else it names."""
    return any(p.search(text) for p in (_DAY_PATTERNS, _DATE_PATTERNS, _TIME_PATTERNS))


_FEELS = r"(?:cold|hot|warm|cool|mild|sunny|humid|wet|dry|windy|rain(?:y|ing)?|snow(?:y|ing)?|freezing)"
# A question about the weather, and not one in which a hot dog or a cold case stands.
WEATHER = re.compile(rf"\b(?:what|how)(?:'s|’s| is| was| will| are)? (?:the )?(?:usual |average |typical |normal )?(?:weather|climate|temperatures?)\b|\b(?:weather|climate) (?:like|be|there|in)\b"
                     rf"|\b(?:is|was|does|did|will|would|can|could) it (?:\w+ )?(?:get |be |feel )?(?:very |too |that |so )?{_FEELS}\b|\bhow {_FEELS} (?:is|was|does|will|can|would|are) (?:it|the weather)\b", re.IGNORECASE)
_SEASON = re.compile(r"\b(?:in|during|over) (?:the |early |late |mid-?)*(?:" + "|".join(_MONTHS) + r")\b(?! \d)|\b(?:in|during|over|this|next|every) (?:the |early |late |mid-?)*(?:spring|summer|winter)(?:time)?\b(?! (?:lake|falls|city|park|hill))"
                     r"|\b(?:in|during|this|next|every) (?:the )?(?:autumn|fall)\b", re.IGNORECASE)


def of_a_season(text: str) -> bool:
    """A question on the weather of a season or a month: no forecast knows it, and "spring" is no town."""
    return WEATHER.search(text) is not None and _SEASON.search(text) is not None and re.search(r"\b(?:today|tomorrow|tonight|now|news|latest|(?:this|next) (?:week|weekend))\b", text, re.IGNORECASE) is None


def _weekday_of(text: str, now: datetime) -> str | None:
    """The day of the week of a date that is named: "March 14, 2027 is a Sunday." Without a year it is the next one."""
    m = _WEEKDAY_OF.search(" ".join(text.split()))
    if m is None:
        return None
    month, day = _MONTHS.index((m["month"] or m["month2"]).lower()) + 1, int(m["day"] or m["day2"])
    try:
        asked = date(int(m["year"] or now.year), month, day)
        if not m["year"] and asked < now.date():
            asked = asked.replace(year=now.year + 1)
    except ValueError:
        return "There is no such date."
    return f"{asked:%B} {asked.day}, {asked.year} {'was' if asked < now.date() else 'is'} a {asked:%A}."


def _clock(text: str, cfg) -> tuple[str, str] | None:
    """The answer from the clock, by the rule that writing has (ask/clock.py), so only when nothing else is asked. None: the reply model answers."""
    from app.local.ask import clock  # lazy: the engine's start does not need it
    from app.local.context import _local_now, device_zone

    now = _local_now(device_zone(cfg))
    if (weekday := _weekday_of(text, now)) is not None:
        return "clock", weekday
    if _TODAY.fullmatch(text):
        return "clock", _date_answer(now)
    if (asked := clock.parsed(text)) is None or _OF_THEIRS.search(asked[1]):
        return None
    what, place, tz = asked
    if place and tz is None:                    # the time here would be a wrong answer, and what they named goes nowhere
        return "clock", f"I don't know the time in {place}."
    there = f" in {place.title() if place.islower() else place}" if place else ""
    now = datetime.now(ZoneInfo(tz)) if tz else now
    if what == "time":
        return "clock", f"It's {now.strftime('%-I:%M %p')}{there}, on {now.strftime('%A')}." if there else _time_answer(now)
    if what == "date":
        return "clock", f"It's {now.strftime('%A, %-d %B %Y')}{there}." if there else _date_answer(now)
    return "clock", f"It's {now.strftime('%A')}{there}." if there else _day_answer(now)


def route(user_text: str, cfg) -> tuple[str, str] | None:
    """Return (source, value) or None.

    ("clock", answer) — answered from OS clock, no LLM call.
    ("search", query) — should be routed to web_search tool.
    None — continue to LLM unchanged.
    """
    text = _SPLIT_YEAR.sub(r"\1, \2", user_text).strip().rstrip(".?!")      # "March 14th? 2027.": the recognizer heard two sentences

    if about_the_clock(text) and not re.search(r'\band\b', text, re.IGNORECASE):
        return _clock(text, cfg)

    # Search path: queries about current facts, weather, news
    if _SEARCH_PATTERNS.search(text) and not of_a_season(text):
        return ("search", text)

    return None


def route_clock(user_text: str, cfg) -> str | None:
    """Legacy helper: returns clock answer str or None (no search routing)."""
    result = route(user_text, cfg)
    if result and result[0] == "clock":
        return result[1]
    return None


def _day_answer(now: datetime) -> str:
    return f"Today is {now.strftime('%A')}."


def _date_answer(now: datetime) -> str:
    return f"Today is {now.strftime('%A, %-d %B %Y')}."


def _time_answer(now: datetime) -> str:
    return f"It's {now.strftime('%-I:%M %p')} {now.strftime('%Z') or 'local time'}."
