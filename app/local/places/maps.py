"""Google Maps, for places near the person: the tool `search_places` of Google's Maps Experience agent tools, over MCP.

Code calls it (app/local/tools/google_maps.py), with the person's own request; no model chooses it. Asked before the map of
OpenStreetMap (service.py) and the web: with no key, over the day's limit or on any fault those answer, as before.

    near(...)       the places for a question of ask/nearby.py, or None

What is kept (Google's rules): the ids of the places and nothing else of Google's. So the answer has two forms. The one that is shown and
said has names, distances and Google's summary. The one that is written down has links made from the ids; what was said is cut by kept.py.

What leaves the device: what is looked for, the time they want, the middle of their town and a distance. No name, address or calendar.
The cheap price holds as long as `page_size` is at most 5 and neither extended details nor a route is asked for: ARGUMENTS has neither.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from urllib.parse import quote, urlsplit

from app.local import answer_blocks, assembled
from app.local.places import saved
from app.local.places.kept import KEPT, LEAD
from app.local.places.osm import Osm, Unavailable, _km, _line
from app.local.tools import google_maps
from app.local.tools import runtime as tool_runtime
from app.local.tools.google_maps import FARTHEST_M
from app.local.tools.runtime import CallContext, ToolFailed, ToolResult

log = logging.getLogger("app.local.places")

HOME = "@home"                  # in the place of a town, when only their address is known: it is never a word of a search
MOST, SPOKEN = 5, 3             # more than five on a page costs twice as much
TELL_AGAIN_DAYS = 180           # how often it has to be said aloud that answers can come from Google Maps
SUMMARY_CHARS = 700
NAME = "Google Maps"            # never changed, wrapped or translated
KEPT_NOTE = "Google's rules let me keep only the links."
NOTICE = "Answers can include information from Google Maps."
TOLD = "Some of what I tell you comes from Google Maps, and the sources are in the chat."
NO_TIMES = "I can't see their bookings, so ask them for a time."
_CREDIT = re.compile(r"\s*[-–|·]\s*Google Maps\s*$")          # Google ends a title with its name; under a link it stays, aloud it is said once
_POINT = re.compile(r"(?<=\w)\.(?=\s|$)|[!?;]+(?=\s|$)")
_LEADS = re.compile(r"^(?:(?:find|show|get|give|tell|look(?:ing)? (?:up|for)|search(?: for)?|recommend|suggest|where(?:'s| is| are)|what(?:'s| is| are)|is there|are there|i(?:'m| am) looking for|i need|i want)\s+(?:me\s+|us\s+)?)+", re.I)


@dataclass(frozen=True)
class Spot:
    id: str
    name: str
    url: str
    km: float | None = None


@dataclass(frozen=True)
class Answer:
    """`text` and `block` are shown and said; `kept` and `kept_block` are written down."""

    text: str
    block: answer_blocks.MapPlaces | None
    kept: str
    kept_block: answer_blocks.MapPlaces | None


# ── the question and the answer ──────────────────────────────────────────────

def _clock(at: time) -> str:
    return f"{at.hour % 12 or 12}{f':{at.minute:02d}' if at.minute else ''} {'am' if at.hour < 12 else 'pm'}"


def words(places, town: str, *, near_a_point: bool) -> str:
    """What is looked for, and the time they said. The town only when nobody knows where it lies."""
    what = _LEADS.sub("", places.what).strip(" .?!,") or places.what
    when = ""
    if places.window is not None:
        when = f" open between {_clock(places.window[0])} and {_clock(places.window[1])} {'tomorrow' if places.day else 'today'}"
    return f"{what}{when}{'' if near_a_point else f' in {town}'}"[:300]


def arguments(query: str, point: tuple[float, float] | None, metres: int) -> dict:
    found = {"text_query": query, "page_size": MOST, "language_code": "en"}
    if point is not None:
        found["location_bias"] = {"circle": {"center": {"latitude": point[0], "longitude": point[1]}, "radius_meters": min(FARTHEST_M, metres)}}
    return found


def _on_google(url: object) -> str | None:
    """An https address of Google's and no other."""
    if not isinstance(url, str) or len(url) > 1_000:
        return None
    parts = urlsplit(url)
    host = parts.hostname or ""
    return url if parts.scheme == "https" and (host == "maps.app.goo.gl" or re.fullmatch(r"(?:www\.|maps\.)?google\.[a-z.]{2,6}", host)) else None


def link(place_id: str, looked_for: str) -> str:
    """The address of a place from its id alone, as Google documents it."""
    return f"https://www.google.com/maps/search/?api=1&query={quote(looked_for[:120])}&query_place_id={quote(place_id)}"


def read(found: object, query: str, point: tuple[float, float] | None, metres: int) -> tuple[list[Spot], str]:
    """(the places in Google's order, what Google writes about them). One without a name or an id is left out, and so is one that lies
    clearly outside: the point only draws the search towards it."""
    if not isinstance(found, Mapping):
        return [], ""
    spots = []
    for p in found.get("places") or []:
        if not isinstance(p, Mapping):
            continue
        links, credit = p.get("googleMapsLinks") or {}, p.get("attribution") or {}
        place_id, at = str(p.get("id") or "").strip(), p.get("location") or {}
        name = " ".join(_line(credit.get("title"), 90).split())
        if not name or not re.fullmatch(r"[\w-]{5,300}", place_id):
            continue
        km = None
        if point is not None and isinstance(at.get("latitude"), int | float) and isinstance(at.get("longitude"), int | float):
            km = round(_km(point[0], point[1], at["latitude"], at["longitude"]), 1)
            if km * 1000 > metres * 1.2 + 200:
                continue
        spots.append(Spot(place_id, name, _on_google(links.get("placeUrl")) or _on_google(credit.get("url")) or link(place_id, query), km))
    about = re.sub(r"\s*\[\d+(?:,\s*\d+)*\]", "", str(found.get("summary") or ""))
    about = " ".join(_line(about, 4_000).replace("#", " ").split())
    if len(about) > SUMMARY_CHARS:
        about = about[:SUMMARY_CHARS].rsplit(". ", 1)[0].rstrip(".") + "."
    return spots[:MOST], about


def _away(spot: Spot) -> str:
    return "" if spot.km is None else ", under 100 m away" if spot.km < 0.1 else f", {spot.km:.1f} km away"


def titled(place: answer_blocks.MapPlace) -> str:
    return place.title if place.km is None else f"{_CREDIT.sub('', place.title)}, {place.km:.1f} km"


def bare_name(title: str) -> str:
    """The name of a place without Google's own at its end."""
    return _CREDIT.sub("", title).strip() or title


def for_the_ear(name: str) -> str:
    """No point that would end the sentence in which the name stands."""
    return " ".join(_POINT.sub("", _CREDIT.sub("", name)).split()) or name


def written(spots: list[Spot], about: str, query: str, town: str, *, times: bool, tell: bool, from_home: bool = False) -> Answer:
    first = [f"{for_the_ear(s.name)}{_away(s)}" for s in spots[:SPOKEN]]
    lead = LEAD + ("; ".join(first[:-1]) + f"; and {first[-1]}" if len(first) > 1 else first[0]) + "."
    after = " ".join(filter(None, (NO_TIMES if times else "", TOLD if tell else "")))
    rows = "\n".join(f"- **{_CREDIT.sub('', s.name)}**{_away(s)}" for s in spots)
    near = "Near your home" if from_home else f"Near {town}"
    notes = [f"Distances are from {'your home' if from_home else f'the middle of {town}'}, as the crow flies." if any(s.km is not None for s in spots) else "", NOTICE, NO_TIMES if times else ""]
    note = " ".join(filter(None, notes))
    text = f"{lead}{f' {after}' if after else ''}\n\n{rows}" + (f"\n\n{about}" if about else "") + f"\n\n{NAME}\n\n{note}"
    links = [link(s.id, query) for s in spots]
    return Answer(
        text=text,
        block=answer_blocks.MapPlaces(title=near, about=about or None, note=note,
                                      items=[answer_blocks.MapPlace(id=s.id, title=s.name, url=s.url, km=s.km) for s in spots]),
        kept=f"{KEPT} {KEPT_NOTE}\n\n" + "\n".join(f"- Place {n}: {u}" for n, u in enumerate(links, 1)),
        kept_block=answer_blocks.MapPlaces(title=near, note=KEPT_NOTE,
                                           items=[answer_blocks.MapPlace(id=s.id, title=f"Place {n}", url=u) for n, (s, u) in enumerate(zip(spots, links, strict=True), 1)]))


async def look(app, query: str, point: tuple[float, float] | None, metres: int, ctx: CallContext | None = None) -> tuple[tool_runtime.ToolOutcome, list[Spot], str, Mapping]:
    """One search through the tool runtime, which permits, bounds and records it. The last is Google's answer as it is."""
    got: list = [[], "", {}]

    async def ask(args: dict) -> ToolResult:
        try:
            found = await google_maps.ask(app, arguments(args["query"], point, args["within_m"]))
        except google_maps.MapsFailed as exc:
            raise ToolFailed(exc.code) from None
        got[:] = (*read(found, args["query"], point, args["within_m"]), found if isinstance(found, Mapping) else {})
        return ToolResult(fields={"result_count": len(got[0])}, items=tuple(got[0]))

    out = await tool_runtime.call(app, google_maps.MAPS_SEARCH, {"query": query, "within_m": min(FARTHEST_M, metres)}, ctx or CallContext(session_id=None, turn_id=None), ask)
    return out, *got


async def search(app, query: str, point: tuple[float, float] | None, metres: int) -> tuple[tool_runtime.ToolOutcome, list[Spot], str]:
    return (await look(app, query, point, metres))[:3]


async def near(app, places, town: str, metres: int, *, spoken: bool) -> Answer | None:
    """The answer for a question about places near them, or None: then the next source answers. Never raises."""
    try:
        if await google_maps.state(app) is not None:
            return None
        lives = await saved.home(app) if town == HOME or town == await assembled.place_of(app) else None      # near them means near their home, when they saved it
        point = await saved.point_of(app, lives) if lives is not None else None
        from_home = point is not None
        if not from_home and town == HOME:
            return None
        if not from_home:
            try:
                point = await Osm(app.state.store.pool).town(town)
            except Unavailable:
                pass                # then the town goes with the words
        query = words(places, town, near_a_point=point is not None)
        out, spots, about = await search(app, query, point, metres)
        log.info("maps: status=%s code=%s found=%d", out.status, out.error_code, len(spots))
        if not out.executed or not spots:
            return None
        return written(spots, about, query, town, from_home=from_home, times=places.window is not None, tell=spoken and await google_maps.tell(app, TELL_AGAIN_DAYS))
    except Exception as exc:  # noqa: BLE001 - the other sources are there
        log.warning("maps: not looked up error=%s", type(exc).__name__)
        return None
