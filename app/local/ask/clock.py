"""The time and the day, here or in a city, told by rule: no model, no search, and nothing leaves the machine."""

from __future__ import annotations

import re
from datetime import datetime
from functools import cache
from zoneinfo import ZoneInfo, available_timezones

_ASKED = re.compile(r"(?:(?:hey |ok )?vox[, ]+)?(?:(?:can you |please )?tell me )?(?:what(?:'s| is| are)? ?|)(?:the )?(?:current |local )?(?P<what>time|date|day)(?: of the week)?(?: is it| it is| is)?(?: today)?"
                    r"(?:(?: right)? now)?(?: (?:in|at) (?:the )?(?P<place>[a-z][a-z .'\-]{1,40}?))?(?:(?: right)? now| today| please)*", re.I)
# What is said on the way to it: "Stop, stop. What time is it in Rome?", "look up what time it is"
_BEFORE = re.compile(r"^(?:(?:stop|wait|actually|well|no|alright|please|hey|hi|ok|okay|so|and|oh|hmm|sorry|quick one|by the way|one second|hang on|hold on|never mind|vox|look up|check|find out)[\s,.!]+)+(?=\S)", re.I)
# Places that people name and the list of zones does not have under that name.
_ALSO = {"new york city": "America/New_York", "nyc": "America/New_York", "boston": "America/New_York", "washington": "America/New_York", "washington dc": "America/New_York", "miami": "America/New_York",
         "atlanta": "America/New_York", "ottawa": "America/Toronto", "montreal": "America/Toronto", "quebec": "America/Toronto", "calgary": "America/Edmonton", "san francisco": "America/Los_Angeles",
         "seattle": "America/Los_Angeles", "las vegas": "America/Los_Angeles", "san diego": "America/Los_Angeles", "dallas": "America/Chicago", "houston": "America/Chicago", "austin": "America/Chicago",
         "delhi": "Asia/Kolkata", "new delhi": "Asia/Kolkata", "mumbai": "Asia/Kolkata", "bangalore": "Asia/Kolkata", "bengaluru": "Asia/Kolkata", "chennai": "Asia/Kolkata", "hyderabad": "Asia/Kolkata",
         "india": "Asia/Kolkata", "japan": "Asia/Tokyo", "osaka": "Asia/Tokyo", "beijing": "Asia/Shanghai", "china": "Asia/Shanghai", "korea": "Asia/Seoul", "south korea": "Asia/Seoul", "abu dhabi": "Asia/Dubai",
         "uk": "Europe/London", "england": "Europe/London", "germany": "Europe/Berlin", "munich": "Europe/Berlin", "frankfurt": "Europe/Berlin", "hamburg": "Europe/Berlin", "france": "Europe/Paris",
         "italy": "Europe/Rome", "milan": "Europe/Rome", "spain": "Europe/Madrid", "barcelona": "Europe/Madrid", "switzerland": "Europe/Zurich", "geneva": "Europe/Zurich", "utc": "UTC", "gmt": "UTC"}


@cache
def _zones() -> dict[str, str]:
    """The cities of the machine's own list of zones, by name. A name that stands for two different clocks is left out."""
    found: dict[str, set[str]] = {}
    for key in available_timezones():
        area, _, city = key.partition("/")
        if city and area in ("Africa", "America", "Asia", "Atlantic", "Australia", "Europe", "Indian", "Pacific"):
            found.setdefault(city.rsplit("/", 1)[-1].replace("_", " ").casefold(), set()).add(key)
    return {name: next(iter(keys)) for name, keys in found.items() if len(keys) == 1} | _ALSO


def parsed(question: str) -> tuple[str, str, str | None] | None:
    """(time, date or day; the place that is named, or empty; its zone, or None when it is not known here). None when something else is asked."""
    asked = _ASKED.fullmatch(_BEFORE.sub("", " ".join(question.replace("’", "'").split())).rstrip("?!. "))
    if asked is None:
        return None
    place = (asked["place"] or "").strip().rstrip(".")
    return asked["what"].casefold(), place, _zones().get(place.casefold()) if place else None


def told(question: str, now: datetime) -> str | None:
    """The answer, or None when something else is asked or the place is not known here."""
    question = _BEFORE.sub("", " ".join(question.replace("’", "'").split()))
    asked = _ASKED.fullmatch(question.rstrip("?!. "))
    if asked is None or (asked["place"] is None and not re.search(r"\b(?:what|tell|now|is it)\b", question, re.I)):
        return None
    if (place := asked["place"]) is None:
        return f"It is {now:%-H:%M}." if asked["what"].casefold() == "time" else f"It is {now:%A, %B} {now.day}, {now.year}."
    name = _zones().get(place.strip().rstrip(".").casefold())
    if name is None:
        return None
    there = now.astimezone(ZoneInfo(name))
    shown = place.strip() if place.strip() != place.strip().lower() else place.strip().upper() if len(place.strip()) <= 3 else place.strip().title()
    if asked["what"].casefold() != "time":
        return f"In {shown} it is {there:%A, %B} {there.day}, {there.year}."
    apart = (there.date() - now.date()).days
    return f"In {shown} it is {there:%-H:%M}" + (f" on {there:%A}, which is {'tomorrow' if apart > 0 else 'yesterday'} for you." if apart else ".")
