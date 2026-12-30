"""Which kind of place is meant, and the answer. Everything here is code: no model reads what strangers wrote on a map.

None from `near` means that the web is asked, as before: the kind is not known, nothing was found, or the map did not answer.
"""
from __future__ import annotations

import logging
import re

from app.local.places import maps
from app.local.places.osm import CREDIT, Osm, Place, Unavailable
from app.local.tools.network import network_decision, product_mode

log = logging.getLogger("app.local.places")

FAR_KM, FARTHEST_KM = 5.0, 25.0
TOLD = 8
LIST = "\n\n- **"                # where the list begins, which the voice does not read
NO_TIMES = "I can't see their bookings, so ask them for a time."
_CUISINES = {"italian": "italian", "pizza": "pizza", "indian": "indian", "chinese": "chinese", "japanese": "japanese|sushi", "sushi": "sushi", "thai": "thai", "mexican": "mexican",
             "korean": "korean", "vietnamese": "vietnamese", "greek": "greek", "french": "french", "turkish": "turkish", "lebanese": "lebanese", "spanish": "spanish", "ethiopian": "ethiopian"}
_FOOD = re.compile(r"\b(?:restaurants?|(?:place|somewhere|places) (?:to eat|for (?:dinner|lunch))|" + "|".join(_CUISINES) + r")\b", re.I)
# what the words name -> (what it is called, what it is on the map)
_KINDS: tuple[tuple[re.Pattern[str], str, tuple[str, ...]], ...] = (
    (re.compile(r"\bmassages?\b|\bmassage therapists?\b|\bmasseuse\b", re.I), "massage places", ('["shop"="massage"]', '["healthcare:speciality"~"massage",i]')),
    (re.compile(r"\bdentists?\b|\bdental\b", re.I), "dentists", ('["amenity"="dentist"]', '["healthcare"="dentist"]')),
    (re.compile(r"\bpharmac(?:y|ies)\b|\bdrug ?stores?\b|\bchemists?\b", re.I), "pharmacies", ('["amenity"="pharmacy"]',)),
    (re.compile(r"\bgyms?\b|\bfitness (?:cent(?:er|re)s?|studios?|clubs?)\b", re.I), "gyms", ('["leisure"="fitness_centre"]',)),
    (re.compile(r"\bcaf(?:e|é)s?\b|\bcoffee(?: shops?| places?)?\b", re.I), "cafes", ('["amenity"="cafe"]',)),
)


def on(app) -> bool:
    return bool(getattr(getattr(app.state, "settings", None), "places", False)) and product_mode(app) == "personal"


def kind_of(what: str) -> tuple[str, str, tuple[str, ...]] | None:
    """(a key, what they are called, the filters), or None for a kind that is not on the list."""
    for words, called, filters in _KINDS:
        if words.search(what):
            return called, called, filters
    if _FOOD.search(what):
        cuisine = next((c for word, c in _CUISINES.items() if re.search(rf"\b{word}\b", what, re.I)), "")
        if cuisine:
            return f"restaurants:{cuisine}", "restaurants of that kind", (f'["amenity"="restaurant"]["cuisine"~"{cuisine}",i]',)
        return "restaurants", "restaurants", ('["amenity"="restaurant"]',)
    return None


def metres_of(within: str) -> int:
    """"within 5 km", "within 2 miles", "within 15 minutes": as metres. Minutes are on foot, at 80 metres each. Not said: 5 km."""
    m = re.search(r"(\d+(?:[.,]\d+)?|a few|two|three|five|ten)?\s*(km|kilomet|mi(?!n)|min|block)", within, re.I)
    if m is None:
        return int(FAR_KM * 1000)
    said = (m[1] or "1").lower().replace(",", ".")
    n = {"a few": 3.0, "two": 2.0, "three": 3.0, "five": 5.0, "ten": 10.0}.get(said) or float(said)
    metres = n * {"k": 1000, "mi": 1609, "min": 80, "b": 100}[m[2].lower() if m[2].lower() in ("mi", "min") else m[2].lower()[0]]
    return int(min(FARTHEST_KM * 1000, max(300, metres)))


def _km(place: Place) -> str:
    return "under 100 m" if place.km < 0.1 else f"{place.km:.1f} km"


_POINT = re.compile(r"(?<=\w)\.(?=\s|$)|[!?]+(?=\s|$)")


def for_the_ear(name: str) -> str:
    """A name with no point that would end the sentence it is said in: "Ass. Soc. Lusa" is one name, and the voice stops at a point."""
    return " ".join(_POINT.sub("", name).split()) or name


def written(found: list[Place], called: str, town: str, metres: int, *, times: bool) -> str:
    """The nearest three in one sentence, for the ear as well, and then the list, which begins with LIST."""
    first = [f"{for_the_ear(p.name)}, {_km(p)} away" for p in found[:3]]
    lead = f"The nearest {called} on the map: " + ("; ".join(first[:-1]) + f"; and {first[-1]}" if len(first) > 1 else first[0]) + "."
    rows = [f"- **{p.name}**, {_km(p)}" + (f", {p.address}" if p.address else "") + (f". Hours on the map: {p.hours}" if p.hours else "") for p in found[:TOLD]]
    more = f" There are {len(found) - TOLD} more." if len(found) > TOLD else ""
    return (lead + (f" {NO_TIMES}" if times else "") + "\n\n" + "\n".join(rows)
            + f"\n\nWithin {metres / 1000:g} km of the middle of {town}, the nearest first. The map has no reviews, and hours can be out of date.{more} Data: {CREDIT}.")


async def on_google(app, places, town: str, *, spoken: bool) -> maps.Answer | None:
    """The answer from Google Maps, for any kind of place, or None: then `near` is asked, and after it the web."""
    return await maps.near(app, places, town, metres_of(places.within), spoken=spoken) if on(app) and town else None


async def near(app, places, town: str) -> str | None:
    """The answer for a question of ask/nearby.py, or None. Never raises."""
    if not on(app) or not town or (kind := kind_of(places.what)) is None:
        return None
    key, called, filters = kind
    try:
        if not (await network_decision(app, pool=app.state.store.pool)).allowed:
            return None
        osm, metres = Osm(app.state.store.pool), metres_of(places.within)
        point = await osm.town(town)
        found = await osm.around(key, filters, point, metres) if point is not None else []
        log.info("places: kind=%s town_known=%s found=%d", key, point is not None, len(found))
        return written(found, called, town, metres, times=places.window is not None) if found else None
    except Unavailable as exc:
        log.info("places: the map did not answer reason=%s", exc.code)
    except Exception as exc:  # noqa: BLE001 - the web search is there
        log.warning("places: not looked up error=%s", type(exc).__name__)
    return None
