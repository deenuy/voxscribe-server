"""Pre-router: answers deterministic queries without an LLM call, or routes to tools.

Patterns handled (case-insensitive, flexible phrasing):

  Clock (no LLM, no tool; here, or in a place the zone table knows: "what time is it in Tokyo"):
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
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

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


# "... in Tokyo", "... over in New York right now": the place a clock question names. Only "in" names one: "for" and "at" name a person or a
# thing of theirs, and so does a word such as "my". Nothing of it is ever looked up.
_WHERE = re.compile(r"\bin\s+(?!(?:my|our|your|his|her|their|its|this|that|a|an)\b)(?:the\s+)?(?P<place>[a-z][a-z .\-]{1,40}?)(?:\s+(?:right\s+now|now|today|at\s+the\s+moment|currently|please|vox))*$", re.IGNORECASE)
_NO_PLACE = frozenset({"moment", "evening", "morning", "afternoon", "night", "world", "house", "office", "meeting", "me", "you", "us", "my place", "here"})
# What people call a place, where the zone table has another name for it. A country or a state with several zones is not in it.
_CALLED = {"india": "Asia/Kolkata", "mumbai": "Asia/Kolkata", "delhi": "Asia/Kolkata", "new delhi": "Asia/Kolkata", "bangalore": "Asia/Kolkata", "bengaluru": "Asia/Kolkata", "chennai": "Asia/Kolkata",
           "hyderabad": "Asia/Kolkata", "pune": "Asia/Kolkata", "japan": "Asia/Tokyo", "kyoto": "Asia/Tokyo", "osaka": "Asia/Tokyo", "china": "Asia/Shanghai", "beijing": "Asia/Shanghai", "germany": "Europe/Berlin", "munich": "Europe/Berlin",
           "france": "Europe/Paris", "italy": "Europe/Rome", "spain": "Europe/Madrid", "barcelona": "Europe/Madrid", "england": "Europe/London", "uk": "Europe/London", "scotland": "Europe/London", "ireland": "Europe/Dublin", "portugal": "Europe/Lisbon",
           "san francisco": "America/Los_Angeles", "seattle": "America/Los_Angeles", "california": "America/Los_Angeles", "las vegas": "America/Los_Angeles", "boston": "America/New_York", "washington": "America/New_York", "miami": "America/New_York",
           "dallas": "America/Chicago", "houston": "America/Chicago", "austin": "America/Chicago", "montreal": "America/Toronto", "ottawa": "America/Toronto", "calgary": "America/Edmonton", "korea": "Asia/Seoul", "south korea": "Asia/Seoul",
           "abu dhabi": "Asia/Dubai", "israel": "Asia/Jerusalem", "tel aviv": "Asia/Jerusalem", "new zealand": "Pacific/Auckland", "geneva": "Europe/Zurich", "switzerland": "Europe/Zurich", "greece": "Europe/Athens", "turkey": "Europe/Istanbul"}


@lru_cache(maxsize=1)
def _zones() -> dict[str, str]:
    """The city at the end of each zone's name -> the zone: "tokyo" -> Asia/Tokyo."""
    areas = ("Africa/", "America/", "Asia/", "Atlantic/", "Australia/", "Europe/", "Indian/", "Pacific/")
    return {z.rsplit("/", 1)[1].replace("_", " ").lower(): z for z in sorted(available_timezones()) if z.startswith(areas)} | _CALLED


def place_asked(text: str) -> tuple[str, str | None] | None:
    """(the place that a clock question names, its zone or None when nobody here knows it). None: it names none, or asks for no clock."""
    if not any(p.search(text) for p in (_DAY_PATTERNS, _DATE_PATTERNS, _TIME_PATTERNS)):
        return None
    m = _WHERE.search(text.strip().rstrip(".?! "))
    if m is None or (place := " ".join(m["place"].split())).lower() in _NO_PLACE:
        return None
    return place, _zones().get(place.lower())


def route(user_text: str, cfg) -> tuple[str, str] | None:
    """Return (source, value) or None.

    ("clock", answer) — answered from OS clock, no LLM call.
    ("search", query) — should be routed to web_search tool.
    None — continue to LLM unchanged.
    """
    text = user_text.strip().rstrip(".?!")

    # Clock path: short pure date/time/day questions only
    if not re.search(r'\band\b', text, re.IGNORECASE) and len(text.split()) <= 10:
        from app.local.context import _local_now, device_zone
        now, there = _local_now(device_zone(cfg)), ""
        if (named := place_asked(text)) is not None:
            place, tz = named
            if tz is None:                  # the time here would be a wrong answer, and what they named goes nowhere
                return ("clock", f"I don't know the time in {place}.")
            now, there = datetime.now(ZoneInfo(tz)), f" in {place.title() if place.islower() else place}"

        if _DAY_PATTERNS.search(text):
            return ("clock", f"It's {now.strftime('%A')}{there}." if there else _day_answer(now))
        if _DATE_PATTERNS.search(text):
            return ("clock", f"It's {now.strftime('%A, %-d %B %Y')}{there}." if there else _date_answer(now))
        if _TIME_PATTERNS.search(text):
            return ("clock", f"It's {now.strftime('%-I:%M %p')}{there}, on {now.strftime('%A')}." if there else _time_answer(now))

    # Search path: queries about current facts, weather, news
    if _SEARCH_PATTERNS.search(text):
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
