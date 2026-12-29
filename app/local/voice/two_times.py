"""Two times that are a beginning and an end: "from 7 to 9", "between 2 and 3 pm", "9:30-11", and "7 to 9 in the evening", which is no seven minutes to nine. For apple_dialog.py."""
from __future__ import annotations

import re
from datetime import datetime, tzinfo

from app.local.voice import spoken_time as st

_I = re.IGNORECASE
_HOUR = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2}(?:[:.]\d{2})?)"
_MERIDIEM = r"(?:\s*(?:[ap]\.?\s?m\b\.?|o'?\s?clock))"
_CLOCK = (rf"(?:noon|midday|midnight|(?:half|quarter)\s+past\s+{_HOUR}|quarter\s+to\s+{_HOUR}"
          rf"|{_HOUR}(?:[\s-](?:thirty|fifteen|forty[\s-]five))?){_MERIDIEM}?")
FROM_TO = re.compile(rf"\bfrom\s+(?P<start>{_CLOCK})\s+(?:to|until|till)\s+(?P<end>{_CLOCK})(?!\w)", _I)
BETWEEN = re.compile(rf"\b(?:between\s+(?P<start>{_CLOCK})\s+and|from\s+(?P<start2>{_CLOCK})\s*[-–])\s*(?P<end>{_CLOCK})(?!\w)", _I)
# "7 to 9", "9:30-11", "7pm until 9pm": two times with nothing before them that says so.
BARE = re.compile(rf"(?<![\w:.,])(?P<at>at\s+)?(?P<start>{_CLOCK})\s*(?P<by>\bto\b|\btill?\b|\buntil\b|[-–])\s*(?P<end>{_CLOCK})(?![\w:])"
                         r"(?!\s+(?:people|persons|guests|kids|children|friends|colleagues|minutes?|hours?|days|weeks|months|times|pages|items|miles|km|kilometers|kilometres|dollars|percent)\b)", _I)
_MINUTES_BEFORE = {"5", "10", "20", "25"}           # what people say before "to nine" and mean minutes. Nobody says "seven to nine" for it
_MINUTES_IN_WORDS = {"five", "ten"}


def of(rest: str, now: datetime, tz: tzinfo) -> tuple[str, str, str] | str | None:
    """(the start, the end, the rest without both) when it names two times; a question when "10 to 12" can be two hours or ten minutes before one; None: it names no two."""
    m = FROM_TO.search(rest) or BETWEEN.search(rest)
    if m:
        start = m["start"] or m.groupdict().get("start2")
        left = f"{rest[:m.start()]} {rest[m.end():]}"
        # An answer to the question below repeats the two times that stood there before.
        again = BARE.search(left)
        return start, m["end"], f"{left[:again.start()]} {left[again.end():]}" if again and (again["start"], again["end"]) == (start, m["end"]) else left
    m = BARE.search(rest)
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


def with_start(left: str, start: str) -> str:
    """The time where the parser finds it together with "in the evening": before those words, and else at the end."""
    m = re.search(r"\b(?:in the|at) (?:morning|afternoon|evening|night)\b", left, _I)
    return f"{left[:m.start()]}at {start} {left[m.start():]}" if m else f"{left.rstrip(' .!?')} at {start}"
