"""Questions about the person's saved places and the way somewhere, answered by rule and code (docs/tools/google_maps.md).

    told(app, text)     "how long does it take to Kitchener", "how far is the airport from work", "what is my home address": the answer, or
                        None when the words ask for something else. A way that nobody can say is told as that, by rule: a reply model that
                        is asked instead makes up minutes and kilometres

The way starts at their home address when they name no other start. By car it counts the traffic, now or at the time they said. What Google
says of a way is shown and said and not kept (places/kept.py).
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode

from app.local import answer_blocks, assembled
from app.local.places import kept, maps
from app.local.places.saved import FAVOURITE, HOME, SavedPlace, SavedPlaces, meant, point_of
from app.local.places.service import on
from app.local.tools import google_maps
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext, ToolFailed, ToolResult

log = logging.getLogger("app.local.places")

ROUTE = "maps"
NO_HOME = "I don't know your home address yet. Add it under Account, Home and favourite places, and ask me again."
KEPT = "I looked up the way on Google Maps."
NO_WAY = "I couldn't find the way to {to} on Google Maps. Say its full name, or its address."
NOT_NOW = {"no_secret": "I can't look up ways yet: Google Maps needs its key, under Tools.", "credential_refused": "I can't look up ways now: Google refused the key. Look at it under Tools.",
           "allowance_used": "I can't look up more ways now: the limit for Google Maps is reached."}
_DRIVE, _WALK, _BIKE, _TRANSIT = "DRIVE", "WALK", "BICYCLE", "TRANSIT"
_BY = {_DRIVE: "by car", _WALK: "on foot", _BIKE: "by bike", _TRANSIT: "by public transport"}
_LINK = {_DRIVE: "driving", _WALK: "walking", _BIKE: "bicycling", _TRANSIT: "transit"}

_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|please|vox|tell me|show me|can you tell me|do you know|check|what(?:'s| is| would be) (?:the |my )?)[\s,]+)*", re.I)
_ASKS = re.compile(r"^(?:how (?:long|much time|many minutes|far)\b|(?:(?:travel|driving|drive|walking|commute|trip)(?: time)?|time|distance|eta)\b(?= (?:to|from|between|home)\b))", re.I)
_GO = r"(?:get|go|drive|walk|cycle|bike|travel|commute|head|reach|come|be)"
_STOP = r"(?=\s+(?:from|by|on foot|with|in (?:the )?traffic|right now|now|today|tomorrow|tonight|if|when|leaving|at \d|around \d|walking|driving|cycling)\b|$)"
_TO = re.compile(rf"\bto (?P<go>{_GO} (?:to |at )?)?(?P<to>(?!{_GO}\b).+?){_STOP}", re.I)
_REACH = re.compile(rf"\bto reach (?P<to>.+?){_STOP}|\bbetween (?P<from>.+?) and (?P<to2>.+?){_STOP}", re.I)
_HOW_FAR = re.compile(rf"^how far (?:away )?(?:is|are) (?!it\b)(?P<to>.+?){_STOP}", re.I)
_FROM = re.compile(r"\bfrom (?P<from>.+?)(?=\s+(?:to|by|on foot|with|in (?:the )?traffic|right now|now|today|tomorrow|tonight|if|when|leaving|at \d|around \d)\b|$)", re.I)
_HOMEWARD = re.compile(rf"\b(?:{_GO}|time|commute|way) home\b", re.I)
_KNOWN = re.compile(r"(?:the |my )?(?:nearest |closest )?(?:airport|train station|station|office|work|hospital|downtown|city cent(?:re|er)|mall|gym|school|home|house)\b", re.I)
_LEAVE = re.compile(r"\b(?:at|around|by) (\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b", re.I)
_HI = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|please|vox|tell me|can you tell me|do you (?:know|remember))[\s,]+)*(?:what(?:'s| is| was)\s+)?", re.I)
_ADDRESS = re.compile(r"^(?:my (?:(?P<a>home|work|office) )?address|(?:the |my )?(?P<d>home|work|office) address|(?:the )?address of (?:my )?(?P<b>.+)|where(?: is|'s) (?:my )?(?P<c>home|house|office|work))$", re.I)
_SOME = re.compile(r"(?:the|my|our) (?!(?:end|start|beginning|week|weekend|day|year|month|next|first|last|holidays?|deadline|meeting|game|match|movie|show|launch|release|new year|moon|sun)\b)\w", re.I)
_NO_PLACE = re.compile(r"(?:bed|sleep|rest|eat|leave|sea)\b", re.I)
_LIST = re.compile(r"^(?:my |which |the )?(?:saved|favou?rite) (?:places|locations)(?: (?:do i have|are saved|have i saved))?$", re.I)


@dataclass(frozen=True)
class Trip:
    to: str
    start: str = ""                 # empty: from home
    mode: str = _DRIVE
    leave: tuple[int, int, int] | None = None       # hour, minute, days from today
    which: bool = False             # "to the doctor", and no such place is saved: the person is asked for its name


def asks(text: str, places: list[SavedPlace] | None = None) -> Trip | None:
    """The way that the words ask for, or None. "How long to boil an egg" asks for none: what comes after "to" has to be a place."""
    said = _LEAD.sub("", " ".join(text.replace("’", "'").split())).strip(" .?!")
    if _ASKS.match(said) is None:
        return None
    sure, start = False, (m["from"] if (m := _FROM.search(said)) else "")
    if m := _HOW_FAR.match(said):
        to, sure = m["to"], bool(start)
    elif m := _REACH.search(said):
        to, start, sure = m["to"] or m["to2"], m["from"] or start, True
    elif m := _TO.search(said):
        to, sure = m["to"], m["go"] is not None or bool(start)
    elif _HOMEWARD.search(said):
        to = "home"
    else:
        return None
    to = to.strip(" ,")
    if not to or len(to) > 120 or _NO_PLACE.match(to):
        return None
    if not (re.match(r"[A-Z\d]", to) or _KNOWN.match(to) or meant(places or [], to)):
        if _SOME.match(to):
            return Trip(to, which=True)
        if not sure:
            return None
    how = said.casefold()
    mode = (_WALK if re.search(r"\bwalk|on foot", how) else _BIKE if re.search(r"\b(?:bike|cycl|bicycle)", how)
            else _TRANSIT if re.search(r"\b(?:bus|train|transit|subway|metro|tram|public transport)\b(?! station)", how) else _DRIVE)
    leave = None
    if m := _LEAVE.search(said):
        hour, half = int(m[1]), m[3].lower()[0]
        if 1 <= hour <= 12:
            leave = (hour % 12 + (12 if half == "p" else 0), int(m[2] or 0), 1 if "tomorrow" in how else 0)
    return Trip(to, start.strip(" ,"), mode, leave)


def _minutes(seconds: float) -> str:
    n = max(1, round(seconds / 60))
    if n < 60:
        return f"{n} minute{'' if n == 1 else 's'}"
    h, m = divmod(n, 60)
    return f"{h} hour{'' if h == 1 else 's'}" + (f" and {m} minutes" if m else "")


def _far(metres: int) -> str:
    return f"{metres / 1000:.0f} km" if metres >= 10_000 else f"{metres / 1000:.1f} km"


def _open(start: str, to: str, mode: str) -> str:
    return "https://www.google.com/maps/dir/?" + urlencode({"api": 1, **({"origin": start} if start else {}), "destination": to, "travelmode": _LINK[mode]})


async def _route(app, start: dict, to: dict, trip: Trip, now: datetime) -> tuple[float, int] | None:
    """(seconds, metres), or None."""
    args = {"origin": start, "destination": to, "travelMode": trip.mode}
    if trip.mode in (_DRIVE, _TRANSIT):
        args["routingPreference"] = "ROUTING_PREFERENCE_TRAFFIC_AWARE_OPTIMAL"
    if trip.leave is not None:
        at = now.replace(hour=trip.leave[0], minute=trip.leave[1], second=0, microsecond=0) + timedelta(days=trip.leave[2])
        if at > now:
            args["departureTime"] = at.isoformat()
    got: list = []

    async def look(_args: dict) -> ToolResult:
        try:
            found = await google_maps.ask(app, args, tool="compute_routes")
        except google_maps.MapsFailed as exc:
            raise ToolFailed(exc.code) from None
        routes = found.get("routes") if isinstance(found, Mapping) else None
        if isinstance(routes, list) and routes and (m := re.fullmatch(r"(\d+(?:\.\d+)?)s", str(routes[0].get("duration") or ""))):
            got.append((float(m[1]), int(routes[0].get("distanceMeters") or 0)))
        return ToolResult(fields={"result_count": len(got)})
    out = await tool_runtime.call(app, google_maps.MAPS_ROUTE, {"mode": trip.mode}, CallContext(session_id=None, turn_id=None), look)
    log.info("maps: way status=%s code=%s found=%d", out.status, out.error_code, len(got))
    return got[0] if out.executed and got else None


async def _named(app, words: str, lives: SavedPlace | None) -> tuple[dict, str, str]:
    """A place in the person's words. "The airport" and "the nearest station" name none by themselves: the first near their home is meant."""
    if _KNOWN.match(words) is None or lives is None or (point := await point_of(app, lives)) is None:
        return _end(None, words)
    what = re.sub(r"^(?:the |my )?(?:nearest |closest )?", "", words.casefold())
    _out, spots, _about = await maps.search(app, what, point, google_maps.FARTHEST_M)
    # Google also finds what only has to do with it. One that is called so counts, and of airports an international one before a small one.
    called = sorted((s for s in spots if what.split()[-1] in s.name.casefold()), key=lambda s: what == "airport" and "international" not in s.name.casefold())
    if not (called or spots):
        return _end(None, words)
    best = (called or spots)[0]
    return {"placeId": best.id}, maps.for_the_ear(best.name), best.name


def _end(place: SavedPlace | None, words: str) -> tuple[dict, str, str]:
    """(for Google, as it is said, for the link)"""
    if place is not None and place.kind == FAVOURITE:
        return place.waypoint(), re.sub(r"^my ", "your ", words, flags=re.I), place.address         # "the gym", as they said it
    return (place.waypoint(), place.said, place.address) if place is not None else ({"address": words}, words, words)


async def way_to(app, place: SavedPlace) -> tuple[str | None, str, str | None]:
    """For the list of places: (how long the way from home takes, the address that opens it, why there is no time)."""
    places = await SavedPlaces.for_app(app).all()
    lives = next((p for p in places if p.kind == HOME), None)
    url = _open(lives.address if lives is not None else "", place.address, _DRIVE)
    if lives is None or lives.id == place.id:
        return None, url, "no_home"
    if (why := await google_maps.state(app)) is not None:
        return None, url, why
    found = await _route(app, lives.waypoint(), place.waypoint(), Trip(place.label), assembled.now_of(app))
    return (None, url, "nothing") if found is None else (f"About {_minutes(found[0])} by car from home with the traffic now, {_far(found[1])}.", url, None)


async def told(app, text: str) -> maps.Answer | None:
    if not on(app):
        return None
    try:
        return await _told(app, text)
    except Exception as exc:  # noqa: BLE001 - whoever asked goes on as before
        log.warning("maps: a way was not told error=%s", type(exc).__name__)
        return None


def _plain(line: str) -> maps.Answer:
    return maps.Answer(line, None, line, None)


async def _told(app, text: str) -> maps.Answer | None:
    said = _LEAD.sub("", " ".join(text.replace("’", "'").split())).strip(" .?!")
    about_a_place, about_all = _ADDRESS.match(_HI.sub("", " ".join(text.replace("’", "'").split())).strip(" .?!")), _LIST.match(said)
    if about_a_place is None and about_all is None and _ASKS.match(said) is None:
        return None                     # nearly every sentence ends here: nothing was read
    places = await SavedPlaces.for_app(app).all()
    if about_all is not None:
        return _plain(f"You saved {', '.join(p.label for p in places)}." if places else "You have not saved a place yet. You can under Account, Home and favourite places.")
    if about_a_place is not None:
        words = about_a_place["a"] or about_a_place["d"] or about_a_place["b"] or about_a_place["c"] or "home"
        if found := meant(places, words):
            return _plain(" ".join(f"{'Your home address is' if p.kind == HOME else f'{p.label} is at'} {p.address}." for p in found[:3]))
        return _plain(NO_HOME) if re.fullmatch(r"home|house", words, re.I) else None
    if (trip := asks(text, places)) is None:
        return None
    if trip.which:
        return _plain(f"I don't know which place you mean by {re.sub(r'^my ', 'your ', trip.to, flags=re.I)}. Say its name, or save it under Account, Home and favourite places.")
    if (why := await google_maps.state(app)) is not None:
        return _plain(NOT_NOW.get(why, "I can't look up ways now."))
    ends_at, starts_at = meant(places, trip.to), meant(places, trip.start) if trip.start else []
    if (several := next((x for x in (ends_at, starts_at) if len(x) > 1), None)) is not None:
        return _plain(f"You saved {len(several)} of those: {' and '.join(p.label for p in several[:4])}. Ask me again with the name.")
    start = (starts_at or [None])[0] if trip.start and not re.fullmatch(r"(?:here|my (?:current )?location)", trip.start, re.I) else next((p for p in places if p.kind == HOME), None)
    if start is None and not (trip.start and not re.fullmatch(r"(?:here|home|my (?:home|house|current location|location))", trip.start, re.I)):
        return _plain(NO_HOME)
    lives = next((p for p in places if p.kind == HOME), None)
    begins, from_said, from_link = _end(start, trip.start) if start is not None else await _named(app, trip.start, lives)
    ends, to_said, to_link = _end(ends_at[0], trip.to) if ends_at else await _named(app, trip.to, lives)
    if ends == begins:
        return None
    now = assembled.now_of(app)
    if (found := await _route(app, begins, ends, trip, now)) is None:
        return _plain(NO_WAY.format(to=re.sub(r"^my ", "your ", trip.to, flags=re.I)))
    seconds, metres = found
    later = trip.leave is not None and now.replace(hour=trip.leave[0], minute=trip.leave[1]) + timedelta(days=trip.leave[2]) > now
    traffic = "" if trip.mode != _DRIVE else " with the traffic expected then" if later else " with the traffic now"
    line = f"From {from_said} it takes about {_minutes(seconds)} {_BY[trip.mode]} to {to_said}{traffic}, {_far(metres)}."
    kept.mark(line, KEPT)
    url = _open(from_link, to_link, trip.mode)
    theirs = re.sub(r"^my ", "your ", trip.to, flags=re.I)          # in their words: the name that Google gives is not kept
    title = f"{from_said[0].upper()}{from_said[1:]} to {to_said}"
    item = answer_blocks.MapPlace(id="way", title="Open the way in Google Maps", url=url)
    return maps.Answer(
        text=f"{line}\n\n{maps.NAME}",
        block=answer_blocks.MapPlaces(title=title, about=line, note=maps.NOTICE, items=[item]),
        kept=KEPT, kept_block=answer_blocks.MapPlaces(title=f"The way to {theirs}", note="Google's rules let me keep only the link.", items=[answer_blocks.MapPlace(id="way", title=item.title, url=_open(start.address if start is not None else trip.start, theirs if not ends_at else ends_at[0].address, trip.mode))]))


def spoken(answer: maps.Answer) -> str:
    return answer.text.split("\n\n", 1)[0]

