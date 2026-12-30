"""How long the way somewhere takes and how far it is: the one tool that the voice, the chat and the API ask (VOX-TLS-031, docs/places.md).

    travel_estimate(app, destination, origin="home", mode="drive", depart_at=None, arrive_at=None) -> dict      the contract, below: Estimate
    find(...)                                                               the same, with what the next question of a conversation needs

Find both ends, ask Google for the way, check the answer, and give an Estimate. Code calls the provider; no model does, and none sees the
options that cost money. Each call is counted before it is made (tools/google_maps.py).

An Estimate never has the person's home address, the id of that place or coordinates in it. What is not known is null. A time comes from
a way that Google worked out and from nothing else: without one there is the distance in a straight line, and no time.
"""
from __future__ import annotations

import asyncio
import difflib
import logging
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import urlencode

from pydantic import BaseModel, Field

from app.local import assembled
from app.local.places import maps
from app.local.places.osm import _km as straight_km
from app.local.places.saved import HOME, WORK, SavedPlace, SavedPlaces, meant, point_of
from app.local.places.service import on
from app.local.tools import google_maps
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext, ToolFailed, ToolResult

log = logging.getLogger("app.local.places")

DRIVE, WALK, CYCLE, TRANSIT = "drive", "walk", "cycle", "transit"
Mode = Literal["drive", "walk", "cycle", "transit"]
_GOOGLE = {DRIVE: "DRIVE", WALK: "WALK", CYCLE: "BICYCLE", TRANSIT: "TRANSIT"}
_LINK = {DRIVE: "driving", WALK: "walking", CYCLE: "bicycling", TRANSIT: "transit"}
ROUTED = 2                      # of the other places that fit, for so many the way is worked out too
OTHERS = 4
SAME_AIRPORT_KM = 3.0
APART_KM = 0.3                  # nearer to each other than this is one place
NOTICED_MIN, NOTICED = 3, 0.15  # how much longer or shorter than usual counts as another traffic
SURE_MIN = 10                   # a departure that was worked out from a time so wrong is worked out once more
STEP_MIN = 5                    # "leave around 6:40"
GENERIC = re.compile(r"(?:the |my )?(?:nearest |closest )?(?P<what>airport|train station|station|hospital|downtown|city cent(?:re|er)|mall|gym|school)$", re.I)
OF_THEIRS = re.compile(r"(?:the |my )?(?:work|office|workplace|job)$", re.I)
HERE = re.compile(r"(?:my |our )?(?:home|house|place)|here|my (?:current )?location|", re.I)
_PART = re.compile(r"\b(?:gas|fuel|pharmacy|tire|optical|parking|entrance|exit|platform|terminal|atm|pick ?up|car wash|food court|hearing aid|tunnel|shuttle)\b", re.I)
_AROUND = re.compile(r"\b(?:shuttle|parking|hotel|inn|suites|car rental|rent a car|limo|taxi|tunnel|station)\b", re.I)      # beside an airport, or only on the way to it
_CITY = re.compile(r",\s*([A-ZÀ-Þ][\w .'’-]{1,40}?),\s*[A-Z]{2,3}\b")
_STREET = re.compile(r"^\d+\w?\s+\w+")


# ── the contract ─────────────────────────────────────────────────────────────

class Origin(BaseModel):
    label: str
    type: Literal["home", "work", "saved", "place", "address"]


class Destination(BaseModel):
    place_id: str | None = None
    name: str
    area: str | None = None
    maps_url: str | None = None


class Alternative(BaseModel):
    place_id: str | None = None
    name: str
    distance_km: float | None = None


class Estimate(BaseModel):
    """What everybody is told of a way: the voice and the chat say these fields and no others."""

    status: Literal["ok", "needs_choice", "no_home", "not_found", "degraded", "unavailable"]
    origin: Origin | None = None
    destination: Destination | None = None
    alternatives: list[Alternative] = Field(default_factory=list)
    mode: Mode = DRIVE
    distance_km: float | None = None
    distance_type: Literal["route", "straight_line"] | None = None
    duration_min: int | None = None
    duration_typical_min: int | None = Field(None, description="the same way without the traffic of that hour, by car")
    traffic: Literal["lighter", "normal", "heavier"] | None = None
    depart_at: datetime | None = None
    arrive_at: datetime | None = None
    source: Literal["google_maps"] | None = None
    attribution: Literal["Google Maps"] | None = None
    computed_at: datetime


# ── what the engine holds, and gives to nobody ───────────────────────────────

@dataclass(frozen=True)
class End:
    """One end of a way. `way` is for Google. `road_km`: how far it is, when that was worked out for a place that also fits."""

    way: dict
    name: str
    type: str = "place"
    id: str | None = None
    area: str | None = None
    point: tuple[float, float] | None = None
    kept: SavedPlace | None = None
    road_km: float | None = None


@dataclass(frozen=True)
class Found:
    estimate: Estimate
    start: End | None = None
    to: End | None = None
    others: tuple[End, ...] = ()
    why: str = ""                   # a code of tools/google_maps.py, when it could not be asked


# ── the two ends ─────────────────────────────────────────────────────────────

def _bare(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]", "", plain) or text.casefold()


def parted(words: str) -> tuple[str, str]:
    """"Lumen in Norwick": the place, and the town that was named with it."""
    m = re.match(r"(?P<name>.+?),? in (?P<area>[^,]+?)(?:,.*)?$", words.strip(), re.I)
    return (m["name"].strip(), m["area"].strip()) if m else (words.strip(), "")


def _like(said: str, word: str) -> bool:
    a, b = _bare(said), _bare(word)
    return a == b or (len(a) >= 4 and b.startswith(a)) or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def area_of(said: str, *texts: str) -> str | None:
    """The town as Google writes it, for one that was misheard ("norwic"). None: Google says nothing of it."""
    size = len(said.split())
    for text in texts:
        words = re.findall(r"[\w'’-]+", text)
        for n in range(len(words) - size + 1):
            if (word := " ".join(words[n:n + size]))[:1].isupper() and _like(said, word):
                return word
    return None


def cities(names: Sequence[str], summary: str) -> list[str | None]:
    """The town of each place, from the address that Google writes behind its name, when it writes one."""
    found, at = [], 0
    for n, name in enumerate(names):
        begin = summary.find(name, at)
        if begin < 0:
            found.append(None)
            continue
        at = begin + len(name)
        ends = [e for other in names[n + 1:] if (e := summary.find(other, at)) >= 0]
        m = _CITY.search(summary[at:min([at + 260, *ends])])
        found.append(m[1].strip() if m else None)
    return found


def _nearest(ends: Sequence[End], near: tuple[float, float] | None) -> list[End]:
    return list(ends) if near is None else sorted(ends, key=lambda e: straight_km(*near, *e.point) if e.point else 1e9)


def _airport(ends: list[End], near: tuple[float, float] | None) -> list[End]:
    """The one that "the airport" means: the nearest international one that is near enough to drive to, before a small one and before one far
    away. What Google calls it can be the name of something in it, so of those at the same airport one that is called so itself counts."""
    def named(e: End, *words: str) -> bool:
        return all(w in e.name.casefold() for w in words)
    here = [e for e in ends if near is None or e.point is None or straight_km(*near, *e.point) * 1000 <= google_maps.FARTHEST_M]
    tiers = ([e for e in here if named(e, "international", "airport") and not _AROUND.search(e.name)], [e for e in here if named(e, "international", "airport")],
             [e for e in here if named(e, "airport")], [e for e in ends if named(e, "airport")], ends)
    found = _nearest(next((t for t in tiers if t), []), near)
    if not found:
        return []
    same = [e for e in found if e is found[0] or e.point and found[0].point and straight_km(*e.point, *found[0].point) <= SAME_AIRPORT_KM]
    best = next((e for e in same if " - " not in e.name and e.name.casefold().endswith("airport")), found[0])
    return [replace(best, name=next((part for part in best.name.split(" - ") if "airport" in part.casefold()), best.name))]


def pick(ends: list[End], wanted: str, area: str, near: tuple[float, float] | None) -> list[End]:
    """Those that the words mean, the nearest first. `ends` come in Google's order, which counts when nobody knows where the way starts."""
    if area and any(e.area and _like(area, e.area) for e in ends):
        ends = [e for e in ends if e.area is None or _like(area, e.area)]
    if (generic := GENERIC.match(wanted)) is not None:
        word = generic["what"].split()[-1].casefold()
        if word == "airport":           # the flight goes from one, so no other is named
            return _airport(ends, near)
        ends = [e for e in ends if word in e.name.casefold()] or ends
    elif ends:
        said = _bare(re.sub(r"^(?:(?:the|a|an|my|any|nearest|closest)\s+)+|\s+(?:near me|nearby|near here)$", "", wanted, flags=re.I))
        same, begin, within = ([e for e in ends if fits(_bare(e.name))] for fits in (said.__eq__, lambda n: n.startswith(said), lambda n: said in n))
        if same:
            ends = same
        elif begin and begin[0] is within[0]:
            ends = begin
        elif within:                    # a name inside another one ("Garnet"): what Google puts first is meant, and no neighbour
            ends = [e for e in ends if e.name == within[0].name]
    if not _PART.search(wanted):
        ends = [e for e in ends if not _PART.search(e.name)] or ends
    apart: list[End] = []
    for e in _nearest(ends, near):
        if not any(e.id == o.id or (e.point and o.point and straight_km(*e.point, *o.point) < APART_KM) for o in apart):
            apart.append(e)
    return apart[:1 + OTHERS]


def of_saved(place: SavedPlace) -> End:
    kind = place.kind if place.kind in (HOME, WORK) else "saved"
    return End(place.waypoint(), place.label if kind == "saved" else kind, kind, None if kind == HOME else place.place_id, kept=place)


async def _pointed(app, end: End) -> End:
    return end if end.point is not None or end.kept is None else replace(end, point=await point_of(app, end.kept))


async def _look(app, words: str, near: tuple[float, float] | None, lives: SavedPlace | None) -> tuple[list[End], str | None]:
    """(the places that the words can mean, why nothing could be looked up)."""
    if lives is not None and _STREET.match(words) and _bare(lives.address).startswith(_bare(words)):
        return [of_saved(lives)], None                  # they said their own address
    wanted, area = parted(words)
    generic = GENERIC.match(words)
    query = words if generic is None else "international airport" if generic["what"].casefold() == "airport" else generic["what"]
    out, _spots, _about, found = await maps.look(app, query, None if area else near, google_maps.FARTHEST_M)
    if not out.executed or out.error_code:
        return [], out.error_code or "unreachable"
    spots, _ = maps.read(found, query, None, 0)
    points = {str(p.get("id")): (at["latitude"], at["longitude"]) for p in found.get("places") or [] if isinstance(p, Mapping)
              and isinstance(at := p.get("location"), Mapping) and all(isinstance(at.get(k), int | float) for k in ("latitude", "longitude"))}
    summary = " ".join(str(found.get("summary") or "").replace("*", "").split())[:6_000]
    names = [maps.bare_name(s.name) for s in spots]
    towns = cities(names, summary)
    ends = [End({"placeId": s.id}, name, "place", s.id, town, points.get(s.id)) for s, name, town in zip(spots, names, towns, strict=True)]
    chosen = pick(ends, wanted, area, near)
    if area:                            # the town as they said it, in Google's spelling. Another one that Google names stands as it is
        chosen = [replace(e, area=e.area or area_of(area, e.name, summary) or (area if area[:1].isupper() else area.title())) for e in chosen]
    if lives is not None and lives.place_id:
        chosen = [of_saved(lives) if e.id == lives.place_id else e for e in chosen]
    return chosen, None


# ── the way ──────────────────────────────────────────────────────────────────

async def way(app, start: Mapping, to: Mapping, mode: str = DRIVE, *, depart: datetime | None = None, arrive: datetime | None = None,
              traffic: bool = True) -> tuple[float, int] | None:
    """(seconds, metres) of one way, or None. `traffic`: with that of the hour."""
    args: dict = {"origin": dict(start), "destination": dict(to), "travelMode": _GOOGLE[mode]}
    if traffic and mode in (DRIVE, TRANSIT):
        args["routingPreference"] = "ROUTING_PREFERENCE_TRAFFIC_AWARE_OPTIMAL"
    if arrive is not None:
        args["arrivalTime"] = arrive.isoformat()
    elif depart is not None and depart > assembled.now_of(app):
        args["departureTime"] = depart.isoformat()
    got: list = []

    async def look(_args: dict) -> ToolResult:
        try:
            found = await google_maps.ask(app, args, tool=google_maps.WAYS)
        except google_maps.MapsFailed as exc:
            raise ToolFailed(exc.code) from None
        routes = found.get("routes") if isinstance(found, Mapping) else None
        if isinstance(routes, list) and routes and isinstance(routes[0], Mapping) and (m := re.fullmatch(r"(\d+(?:\.\d+)?)s", str(routes[0].get("duration") or ""))):
            metres = routes[0].get("distanceMeters")
            if float(m[1]) > 0 and isinstance(metres, int) and metres > 0:
                got.append((float(m[1]), metres))
        return ToolResult(fields={"result_count": len(got)})
    out = await tool_runtime.call(app, google_maps.MAPS_ROUTE, {"mode": _GOOGLE[mode]}, CallContext(session_id=None, turn_id=None), look)
    log.info("maps: way status=%s code=%s found=%d", out.status, out.error_code, len(got))
    return got[0] if out.executed and got else None


def credible(found: tuple[float, int] | None, start: End, to: End) -> tuple[float, int] | None:
    """A way that is shorter than the straight line, or faster than anything on a road or a rail here, is none."""
    if found is None or found[1] / found[0] > 90:
        return None
    if start.point and to.point and found[1] / 1000 < straight_km(*start.point, *to.point) * 0.9 - 0.3:
        return None
    return found


def link(to: End, mode: str = DRIVE, start: End | None = None, called: str = "") -> str | None:
    """Opens the way in Google Maps. It never has an address in it: a place without an id has no link, and home is no part of one.
    `called`: the person's own word for it, where Google's name may not be kept."""
    if to.id is None or to.type == HOME:
        return None
    begins = {"origin": start.name, "origin_place_id": start.id} if start is not None and start.type == "place" and start.id and not called else {}
    return "https://www.google.com/maps/dir/?" + urlencode({"api": 1, **begins, "destination": called or to.name, "destination_place_id": to.id, "travelmode": _LINK[mode]})


def minutes(seconds: float) -> int:
    return max(1, int(seconds / 60 + 0.5))


def _kilometres(metres: float) -> float:
    return max(0.1, round(metres / 1000, 1))


def compared(now_min: int, usual_min: int | None) -> str | None:
    if usual_min is None:
        return None
    if abs(now_min - usual_min) < max(NOTICED_MIN, usual_min * NOTICED):
        return "normal"
    return "heavier" if now_min > usual_min else "lighter"


def _down(at: datetime) -> datetime:
    return at.replace(minute=at.minute - at.minute % STEP_MIN, second=0, microsecond=0)


async def _to_be_there(app, start: End, to: End, usual: float | None, arrive: datetime, now: datetime) -> tuple[float, int] | None:
    """By car Google takes a time of departure only, so the way is worked out for the hour at which it has to begin."""
    guess, found = usual or 1800.0, None
    for _ in range(2):
        found = credible(await way(app, start.way, to.way, DRIVE, depart=max(now, arrive - timedelta(seconds=guess))), start, to)
        if found is None or abs(found[0] - guess) <= SURE_MIN * 60:
            break
        guess = found[0]
    return found


async def travel_estimate(app, destination: str, origin: str = "home", mode: str = DRIVE, depart_at: datetime | None = None, arrive_at: datetime | None = None) -> dict:
    """The contract, as plain JSON. `destination` and `origin` are words, or the name of a saved place. Times carry an offset."""
    return (await find(app, destination, origin, mode, depart_at, arrive_at)).estimate.model_dump(mode="json")


async def find(app, destination: str | End, origin: str | End = "home", mode: str = DRIVE, depart_at: datetime | None = None,
               arrive_at: datetime | None = None, *, others: Sequence[End] = ()) -> Found:
    """`destination` and `origin` may be an end that an earlier answer found. `others`: what fitted as well, then."""
    now = assembled.now_of(app)

    def told(status: str, **more) -> Found:
        rest = {k: more.pop(k) or default for k, default in (("start", None), ("to", None), ("others", ()), ("why", "")) if k in more}
        return Found(Estimate(status=status, mode=mode, computed_at=now.replace(microsecond=0), **more), **rest)

    def which(saved: Sequence[SavedPlace]) -> list[Alternative]:
        return [Alternative(place_id=p.place_id, name=p.label) for p in saved[:OTHERS]]
    if not on(app):
        return told("unavailable", why="off")
    if (why := await google_maps.state(app)) not in (None, google_maps.OVER):       # over the day's searches a way between known places can still be asked for
        return told("unavailable", why=why)
    places = await SavedPlaces.for_app(app).all()
    lives = next((p for p in places if p.kind == HOME), None)

    # where it starts: home, unless they said otherwise. Never where the engine stands, and never the middle of a town
    if isinstance(origin, End):
        start = origin
    elif HERE.fullmatch(origin.strip()):
        if lives is None:
            return told("no_home")
        start = of_saved(lives)
    elif saved := meant(places, origin):
        if len(saved) > 1:
            return told("needs_choice", alternatives=which(saved))
        start = of_saved(saved[0])
    else:
        near = await point_of(app, lives) if lives is not None and not parted(origin)[1] else None
        found, why = await _look(app, origin, near, lives)
        if not found:
            return told("unavailable", why=why) if why else told("not_found", why="start")
        start = replace(found[0], type="address", name="that address") if _STREET.match(origin.strip()) and found[0].type != HOME else found[0]
    said = Origin(label=start.name, type=start.type)

    # where it goes
    if isinstance(destination, End):
        start, fits = await _pointed(app, start), [destination, *others]
    elif saved := meant(places, destination):
        if len(saved) > 1:
            return told("needs_choice", origin=said, start=start, alternatives=which(saved))
        fits = [of_saved(saved[0])]
    elif OF_THEIRS.match(destination.strip()):
        return told("needs_choice", origin=said, start=start, why="not_saved")
    else:
        if parted(destination)[1]:              # the town is in the words, so both can be asked at once. Which is nearest is seen afterwards
            start, (fits, why) = await asyncio.gather(_pointed(app, start), _look(app, destination, start.point, lives))
            fits = _nearest(fits, start.point)
        else:
            start = await _pointed(app, start)
            fits, why = await _look(app, destination, start.point, lives)
        if not fits:
            return told("unavailable", origin=said, start=start, why=why) if why else told("not_found", origin=said, start=start)
    if fits[0].way == start.way:
        return told("needs_choice", origin=said, start=start, why="same_place")

    # the ways: with the traffic for the one that is probably nearest, without it for that one and the next few
    routed = fits[:1] if isinstance(destination, End) else fits[:1 + ROUTED]
    arrive_at = arrive_at if arrive_at is not None and arrive_at > now else None
    depart_at = depart_at if depart_at is not None and depart_at > now and arrive_at is None else None
    by_car, at = mode == DRIVE, {"arrive": arrive_at} if mode == TRANSIT and arrive_at else {"depart": depart_at}

    async def ahead(to: End) -> tuple[float, int] | None:
        return credible(await way(app, start.way, to.way, DRIVE, depart=depart_at), start, to) if by_car and arrive_at is None else None

    async def plain(to: End) -> tuple[float, int] | None:
        return credible(await way(app, start.way, to.way, mode, traffic=not by_car, **at), start, to)
    found, *usual = await asyncio.gather(ahead(fits[0]), *(plain(e) for e in routed))
    by_road = sorted((u[1], n) for n, u in enumerate(usual) if u is not None)
    first = by_road[0][1] if len(by_road) == len(routed) else 0          # nearer by road than in a straight line
    fits = [replace(e, road_km=_kilometres(usual[n][1]) if usual[n] else None) if n < len(routed) else e for n, e in enumerate(fits)]
    to, rest = fits[first], tuple(e for n, e in enumerate(fits) if n != first)
    if first:
        found = await ahead(to)
    if by_car and arrive_at is not None:
        found = await _to_be_there(app, start, to, usual[first][0] if usual[first] else None, arrive_at, now)
    with_traffic, found = by_car and found is not None, found or usual[first]       # without the traffic, when only that is known: then nothing is said about it

    # what is known, and nothing else
    held = {"origin": said, "destination": Destination(place_id=to.id, name=to.name, area=to.area, maps_url=link(to, mode, start)),
            "alternatives": [Alternative(place_id=e.id, name=e.name, distance_km=e.road_km) for e in rest], "start": start, "to": to, "others": rest}
    if found is None:
        to = await _pointed(app, to)
        if start.point is None or to.point is None:
            return told("unavailable", **held, why=why or "no_way")
        return told("degraded", **held, distance_km=_kilometres(straight_km(*start.point, *to.point) * 1000), distance_type="straight_line",
                    source="google_maps", attribution=maps.NAME)
    takes, typical = minutes(found[0]), minutes(usual[first][0]) if with_traffic and usual[first] else None
    leaves = _down(arrive_at - timedelta(minutes=takes)) if arrive_at else (depart_at or now).replace(second=0, microsecond=0)
    return told("ok", **held, distance_km=_kilometres(found[1]), distance_type="route", duration_min=takes, duration_typical_min=typical, traffic=compared(takes, typical),
                depart_at=leaves, arrive_at=arrive_at or leaves + timedelta(minutes=takes), source="google_maps", attribution=maps.NAME)
