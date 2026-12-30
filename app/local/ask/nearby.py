"""Places near the person (VOX-ASK, VOX-RPL): "a good physiotherapist within 5 km, free 4 to 8 pm".

    asks(text)        the rule: the words ask for a place near them. Shared by writing (helper.decide) and voice (turns/one.py)
    prepare(...)      where they live, as they said it themselves (the profile, Personalize, or "I live in ..." in memory). It is asked
                      for once when nobody knows it, and then kept through the memory tool, like any "remember that ..."
    request(...)      the words that go to the web: what is looked for, and the town. Nothing else of the person goes with them:
                      no name, no address and nothing of the calendar
    free(...)         with a time window in the question: when they are free in it, computed from the calendar by code

The source of places is the web search that is configured, with the town in the request. Nothing of what the person keeps is
looked through for such a question: no notes, no lists and no books. Only with VOXSCRIBE_ONE_VOX on (app/local/assembled.py).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from app.local import assembled
from app.local.ask import remember
from app.local.ask.tools import read_calendar
from app.local.ask.tools.base import Look
from app.local.places import saved

log = logging.getLogger("app.local.ask.nearby")

WHICH_PLACE = "Which town or area should I look in? I'll keep it as where you live, and you can change it under Memory."
SHORTEST = timedelta(minutes=30)        # a shorter gap is no free time for an appointment
TOWN_WORDS = 6

_NEAR_ME = re.compile(r"\b(?:near(?:by| me| here| my (?:home|house|place|flat|apartment|office))|around (?:here|me)|close (?:to (?:me|here|home)|by)"
                      r"|in my (?:area|neighbou?rhood|town|city)|(?:the )?(?:closest|nearest)|(?:with)?in walking distance)\b", re.I)
_WITHIN = re.compile(r"\bwithin (?:a |an )?(?:(?:\d+(?:[.,]\d+)?|a few|two|three|five|ten)\s*)?(?:km|kms|kilomet(?:er|re)s?|mi|miles?|minutes?|mins?|blocks?)\b"
                     r"(?P<of>(?: (?:walk|drive|radius))?(?: (?:of|from) (?:me|here|home|my \w+))?)", re.I)
_HOUR = r"(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?"
_WINDOW = re.compile(rf"(?P<lead>(?:,?\s*(?:and|that(?:'s| is| are)|when i(?:'m| am)|while i(?:'m| am))\s+)?(?:,?\s*(?:free|available|open)\s+)?(?:(?:between|from)\s+)?)"
                     rf"\b{_HOUR}\s*(?:-|–|—|to|and|until|till)\s*{_HOUR}(?!\s*(?:km|kms|mi|miles?|minutes?|mins?|blocks?|options?|stars?|people)\b)", re.I)
_DAY = re.compile(r",?\s*\b(today|tomorrow|tonight|this (?:afternoon|evening|morning))\b", re.I)
_POLITE = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|please|vox)[\s,]+)*(?:(?:can|could|would|will) you (?:please )?)?", re.I)
_TOWN = re.compile(r"^(?:(?:i(?:'m| am)|i live|we(?:'re| are)|we live|it(?:'s| is)|look|search|try|use)\s+)?(?:(?:in|near|around|at)\s+)?(?P<town>[^\W\d_][\w' .,-]{1,60}?)[.! ]*$", re.I)
_NO_TOWN = {"yes", "no", "ok", "okay", "sure", "never mind", "nevermind", "cancel", "nothing", "here", "home", "not now", "stop", "thanks", "thank you", "skip", "me"}


@dataclass(frozen=True)
class Places:
    what: str                               # what is looked for, without "near me" and without the time
    within: str = ""                        # "within 5 km", as they said it
    window: tuple[time, time] | None = None     # the time of day they want to be free in
    day: int = 0                            # days from today


def _hour(hour: str, minute: str | None, half: str) -> time | None:
    h, m = int(hour), int(minute or 0)
    if h > 23 or m > 59 or half and not 1 <= h <= 12:
        return None
    if half:
        h = h % 12 + (12 if half == "p" else 0)
    return time(h, m)


def _window(text: str) -> tuple[re.Match[str], time, time] | None:
    """The time window of the question. "4-8 PM" is four to eight in the afternoon; with no half of the day said, the reading
    between seven and seven. A pair of numbers that no word marks as a time is none."""
    for m in _WINDOW.finditer(text):
        h1, m1, a1, h2, m2, a2 = m.group(2, 3, 4, 5, 6, 7)
        a1, a2 = (a1 or "").lower()[:1], (a2 or "").lower()[:1]
        if not (a1 or a2 or re.search(r"\b(?:free|available|open|between|from)\b", m["lead"], re.I)):
            continue
        if a2 and not a1:
            a1 = a2 if int(h1) % 12 < int(h2) % 12 else "a" if a2 == "p" else "p"
        elif a1 and not a2:
            a2 = a1 if int(h1) % 12 < int(h2) % 12 else "p" if a1 == "a" else "a"
        elif not a1:
            a1, a2 = ("p" if int(h1) < 7 else ""), ("p" if int(h2) <= 7 or int(h1) < 7 and int(h2) < 12 else "")
        begins, ends = _hour(h1, m1, a1), _hour(h2, m2, a2)
        if begins is not None and ends is not None and begins < ends:
            return m, begins, ends
    return None


def asks(text: str) -> Places | None:
    """What the words ask for near the person, or None: they say "near me", "nearby", "the nearest" or "within 5 km"."""
    said = " ".join(text.replace("’", "'").split())
    within = _WITHIN.search(said)
    if within is None and _NEAR_ME.search(said) is None:
        return None
    found, day = _window(said), 0
    if found is not None:
        day = 1 if re.search(r"\btomorrow\b", said, re.I) else 0
        said = _DAY.sub("", said[: found[0].start()] + " " + said[found[0].end():])
    what = _NEAR_ME.sub(" ", _WITHIN.sub(" ", said))
    what = re.sub(r"\s+([,.?!])", r"\1", " ".join(_POLITE.sub("", what).split()))
    what = re.sub(r"(?:[,.?!]\s*)+$|^[,.\s]+|,(?=,)", "", what).strip()
    if not re.search(r"[^\W\d_]{3}", what):
        return None
    return Places(what, within.group(0).removesuffix(within["of"]) if within else "", (found[1], found[2]) if found else None, day)


def town_said(text: str) -> str | None:
    """The town in an answer to WHICH_PLACE: "Lisbon", "I'm in Lisbon", "near Porto". None for anything else."""
    said = " ".join(text.replace("’", "'").split())
    if not said or said.endswith("?") or len(said.split()) > TOWN_WORDS or (m := _TOWN.match(said)) is None:
        return None
    town = m["town"].strip(" .,")
    return None if town.casefold() in _NO_TOWN or len(town) < 2 else town


def request(places: Places, town: str) -> str:
    """The words for the web: what is looked for, and where. The town is all of the person that goes with them."""
    what = places.what if town.casefold() in places.what.casefold() else f"{places.what} in {town}"
    return f"{what}, {places.within}" if places.within else what


def free_in(items: list[dict], begins: datetime, ends: datetime) -> tuple[list[tuple[datetime, datetime, str]], list[tuple[datetime, datetime]]]:
    """(what stands in the window, the stretches of it in which nothing stands). An entry of a whole day takes no time away."""
    taken = sorted((max(datetime.fromisoformat(i["start"]).astimezone(begins.tzinfo), begins), min(datetime.fromisoformat(i["end"]).astimezone(begins.tzinfo), ends), i["title"])
                   for i in items if not i["allDay"] and datetime.fromisoformat(i["start"]) < ends and datetime.fromisoformat(i["end"]) > begins)
    slots, at = [], begins
    for a, b, _ in taken:
        if a - at >= SHORTEST:
            slots.append((at, a))
        at = max(at, b)
    if ends - at >= SHORTEST:
        slots.append((at, ends))
    return taken, slots


def _clock(at: datetime) -> str:
    return f"{at:%-H:%M}"


def free_words(items: list[dict], begins: datetime, ends: datetime, day: str) -> str:
    """One paragraph, written by code from the entries: what stands in the window, and when they are free in it."""
    taken, slots = free_in(items, begins, ends)
    span = f"{day} between {_clock(begins)} and {_clock(ends)}"
    if not taken:
        return f"Your calendar is free {span}."
    stands = ", ".join(f"\"{title}\" from {_clock(a)} to {_clock(b)}" for a, b, title in taken)
    free = " and ".join(f"from {_clock(a)} to {_clock(b)}" for a, b in slots)
    return f"On your calendar {span}: {stands}. " + (f"You are free {free}." if slots else "No half hour of it is free.")


def free_said(paragraph: str) -> str:
    """The same for the ear: when they are free, and not what stands in the calendar. The places need the room, and a title is not read out unasked."""
    at = max(paragraph.rfind("You are free "), paragraph.rfind("No half hour of it "))
    return paragraph[at:] if at > 0 else paragraph


async def free(look: Look, places: Places) -> str:
    """When the person is free in the window they said, from their calendar. Empty when it cannot be read: the places are still told."""
    if places.window is None:
        return ""
    on = (look.now + timedelta(days=places.day)).date()
    begins, ends = datetime.combine(on, places.window[0], look.now.tzinfo), datetime.combine(on, places.window[1], look.now.tzinfo)
    day = "tomorrow" if places.day else "today"
    if ends <= look.now:
        return f"{_clock(begins)} to {_clock(ends)} today is already over, so I did not look at your calendar for it."
    try:
        found = await read_calendar.events_between(look, begins, ends, day)
    except Exception as exc:  # noqa: BLE001 - the calendar is an extra here: without it the places are still the answer
        log.info("nearby: the calendar was not read reason=%s", getattr(exc, "code", type(exc).__name__))
        return ""
    return free_words(found.get("items", []), max(begins, look.now.replace(second=0, microsecond=0)), ends, day)


async def prepare(app, places: Places, look: Look, thread: str, town: str = "") -> tuple[str | None, str, list[str]]:
    """(the request for the web, the paragraph on free time, what was remembered). The request is None when nobody knows where
    they live: then WHICH_PLACE is the answer, once. `town`: what they answered to it; it is kept as they said it."""
    kept: list[str] = []
    if town:
        try:
            _, done = await remember.first(app, None, thread, f"Remember that I live in {town}.")
            kept = [d.line for d in done]
        except Exception as exc:  # noqa: BLE001 - not kept: it is asked for again another time, and this question is still answered
            log.info("nearby: the place was not kept reason=%s", getattr(exc, "code", type(exc).__name__))
    town = town or await assembled.place_of(app)
    if not town:
        if await saved.home(app) is None:
            return None, "", kept
        return places.what, await free(look, places), kept      # their address is known to code and is no word of a search
    return request(places, town), await free(look, places), kept
