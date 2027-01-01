"""Questions about the way somewhere and about the person's saved places, read and answered by rule (VOX-TLS-031, docs/places.md).

    told(app, text, session)    "how far to reach the library in Norwick", "and by bus?", "when should I leave to get there by 7?", "what is my
                                home address": the answer, or None when the words ask for something else

The words are parsed here into {destination, origin, mode, time}; travel.py finds the places and the way; here its Estimate is put into
words, for the ear and for the chat, from its fields and from nothing else. A way that nobody can say is told as that: a reply model that
is asked instead makes up minutes and kilometres.

What the last answer was about is held for half an hour in memory, for each conversation, so that the next question can go on from it. A
spoken session ends after a silence, so the next one goes on from the last spoken way as well, when it says how or when. It
is there before anything is looked up, so an answer that was interrupted can be asked about too. Nothing of it is written down.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from app.local import answer_blocks, assembled, epoch, outgoing, tenancy
from app.local.counting import form
from app.local.places import kept, maps, travel
from app.local.places.saved import HOME, SavedPlace, SavedPlaces, meant
from app.local.places.service import on
from app.local.places.travel import CYCLE, DRIVE, TRANSIT, WALK, End, Estimate, Found
from app.local.tools import google_maps

log = logging.getLogger("app.local.places")

ROUTE = "maps"
NO_HOME = "I need your home address first. You can add it in settings."
KEPT = "I looked up the way on Google Maps."
NOT_NOW = {"no_secret": "I can't look up ways yet. Google Maps needs its key, under Tools.", "credential_refused": "I can't look up ways now. Google refused the key, so look at it under Tools.",
           "allowance_used": "I can't look up more places now. The limit for Google Maps is reached.", "no_way": "I couldn't get a travel time right now."}
WHERE_TO = "Tell me where you want to go, and I'll look it up."
BY_WHEN = "What time do you want to be there?"
SAME = "Those are the same place. Where do you want to go?"
_BY = {DRIVE: "by car", WALK: "on foot", CYCLE: "by bike", TRANSIT: "by public transit"}

# ── the words of a question ──────────────────────────────────────────────────

_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|please|vox|tell me|show me|can you tell me|do you know|check|what(?:'s| is| would be) (?:the |my )?(?=(?:travel|driving|drive|walking|commute|trip|time|distance|eta)\b))[\s,]+|what(?:'s| is| would be) (?:the |my )?(?=(?:travel|driving|drive|walking|commute|trip|distance|eta)\b))*", re.I)
_ASKS = re.compile(r"^(?:and )?(?:how (?:long|much time|many minutes|far)\b|(?:(?:travel|driving|drive|walking|commute|trip)(?: time)?|time|distance|eta)\b(?= (?:to|from|between|home)\b))", re.I)
_LEAVING = re.compile(r"^(?:and )?(?:when|what time|how early|at what time) (?:should|do|would|must|can|could|will) (?:i|we) (?:need to |have to |want to |be )?(?:leave|leaving|go|head (?:out|off)|set (?:off|out)|start)\b", re.I)
_GO = r"(?:get|go|drive|walk|cycle|bike|travel|commute|head|reach|come|be|arrive|make it)"
_ENDS = (r"\s+(?:from|by|before|on foot|using|via|with|for an? \d|in (?:the )?traffic|on (?:the |a )?(?:bus|train|subway|bike)|right now|now|today|tomorrow|tonight|this (?:morning|afternoon|evening)|if|when|leaving"
         r"|at (?:\d|noon)|around \d|walking|driving|cycling|biking|taking)\b|$")
_STOP = f"(?={_ENDS})"
_TO = re.compile(rf"\bto (?P<go>{_GO} (?:to |at |in )?)?(?P<to>(?!{_GO}\b).+?){_STOP}", re.I)
_REACH = re.compile(rf"\bto reach (?P<to>.+?){_STOP}|\bbetween (?P<from>.+?) and (?P<to2>.+?){_STOP}", re.I)
_HOW_FAR = re.compile(rf"^(?:and )?how far (?:away )?(?:is|are) (?!it\b)(?P<to>.+?)(?: away)?{_STOP}", re.I)
_FROM = re.compile(rf"\bfrom (?P<from>.+?)(?=\s+to\b|{_ENDS})", re.I)
_BETWEEN_TWO = re.compile(rf"^(?:and |what about |how about )?from (?P<from>.+?) to (?P<to>.+?){_STOP}", re.I)
_HOMEWARD = re.compile(rf"\b(?:{_GO}|time|commute|way) home\b", re.I)
_KNOWN = re.compile(r"(?:the |my )?(?:nearest |closest )?(?:airport|train station|station|office|work|hospital|downtown|city cent(?:re|er)|mall|gym|school|home|house)\b", re.I)
_LANDMARK = re.compile(r"\b(?:airport|station|mall|cent(?:re|er)|hospital|university|college|library|museum|park|theatre|cinemas?|hotel|street|avenue|road)\b", re.I)
_TIMELY = (r"(?:end|start|beginning|middle|weekend|weeks?|days?|years?|months?|next|first|last|rest|holidays?|christmas|easter|deadline|meeting|game|match|movie|show|launch|release|new year|summer|winter|spring|fall|autumn"
           r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day|january|february|march|april|may|june|july|august|september|october|november|december)")
_NEVER = re.compile(rf"(?:(?:the |my |our |your |this |that )?(?:{_TIMELY}|moon|sun|earth|mars|venus|jupiter|saturn|mercury|stars?|galaxy|horizon|truth)\b|too far|bed$|sleep|rest$|eat|leave|sea level|done\b|over$|finished|\d+(?:[.,:]\d+)?(?: (?:%|percent|km|kilomet\w+|miles?|am|pm))?$"
                    r"|(?:i|we|you|he|she|they|people|everyone|someone|this|that|his|her|its|your|their)\b(?! (?:place|house|office)))", re.I)
_BY_WHAT = re.compile(r"\b(?:by (?:car|bike|bicycle|bus|train|subway|metro|tram|(?:public )?transit|public transport)|on foot)\b", re.I)
_AGAIN = re.compile(r"(?:and )?(?:how (?:long|far)(?: (?:is|does|would|will|was) (?:it|that|this)(?: (?:take|be))?(?: to get there)?| away is it)?|(?:when|what time) (?:should|do|must) (?:i|we) (?:need to |have to )?(?:leave|go))(?: then| now)?$", re.I)
_THERE = re.compile(r"(?:there|it|that|that place|the place|the same place)(?: (?:on time|in time))?$", re.I)
_SOME = re.compile(r"(?:the|my|our) [a-z]")
_UNITS = re.compile(r" in (?:the |a |an |my |his |her |our |their |its |light|astronomical|km\b|kilomet|miles?\b|minutes?\b|hours?\b|met(?:er|re)s?\b|feet\b|terms|general|total|time\b|person\b|theory|real life)", re.I)
_MODES = ((DRIVE, r"driv(?:e|ing)|by car|(?:the|my) car|car|taxi|cab|uber"), (WALK, r"walk(?:ing|able)?|on foot|foot"), (CYCLE, r"(?:bike|biking|cycle|cycling|bicycle)"),
          (TRANSIT, r"(?:public )?transit|public transport(?:ation)?|(?:bus|train|subway|metro|tram|streetcar)(?! (?:station|terminal|stop))"))
_FILLER = frozenset("and or so then ok okay please what how about if when is it its it's be i i'd we were would could can should will do does did go going went to take takes taking took get getting use using by on in the a an with via for of my me"
                    " that this there long far much many time minutes instead now today right away just rather leave leaving left arrive arriving by-car reach still need have want show movie film game meeting dinner lunch appointment reservation flight concert at around before".split())
_OTHER = re.compile(r"^(?:and |so |what about |how about |how far is |how long to |how long is it to |ok )*(?:the |that )?(?:other|second|next|another|further|farther) (?:one|place|location|branch)s?(?: then| instead)?$", re.I)
_INSTEAD = re.compile(rf"^(?:(?:and|what about|how about|no|sorry|actually)[\s,]+)*(?P<how>to|getting to|going to|i meant?|i was thinking of|make (?:that|it)|from|starting from|leaving from|if i (?:leave|start) from) (?P<where>.+?){_STOP}", re.I)

_HI = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|please|vox|tell me|can you tell me|do you (?:know|remember))[\s,]+)*(?:what(?:'s| is| was)\s+)?", re.I)
_ADDRESS = re.compile(r"^(?:my (?:(?P<a>home|work|office) )?address|(?:the |my )?(?P<d>home|work|office) address|(?:the )?address of (?:my )?(?P<b>.+)|where(?: is|'s) (?:my )?(?P<c>home|house|office|work))$", re.I)
_LIST = re.compile(r"^(?:my |which |the )?(?:saved|favou?rite) (?:places|locations)(?: (?:do i have|are saved|have i saved))?$", re.I)


# ── a time of day ────────────────────────────────────────────────────────────

_HOURS = {w: n for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_MINUTES = {"fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "forty-five": 45, "o'clock": 0}
_HOUR = rf"(?:(?P<half>half past|quarter past|quarter to) )?(?P<h>\d{{1,2}}|{'|'.join(_HOURS)})(?!\d)(?:[:.](?P<m>\d{{2}})| (?P<mw>{'|'.join(_MINUTES)}))?\s*(?P<ap>[ap]\.?m\b\.?)?"
_WHEN = re.compile(rf"\b(?P<how>(?:arriv\w+|be there|get there|make it|there)\s+(?:by|at|before|for|around)|(?:leav\w+|depart\w*|go|start\w*)\s+(?:at|around|after)|by|before|for(?: an?| the| my)?|at|around|about)\s+"
                   rf"(?:(?P<noon>noon|midnight)|{_HOUR})(?!\s*(?:%|percent|km\b|kilomet|miles?\b|minutes?\b|min\b|hours?\b|people|bus|train|stops?\b|(?-i:[A-Z][a-z])))(?=\W|$)", re.I)
_ALONE = re.compile(rf"^(?:(?:by|at|around|for|before) )?(?:(?P<noon>noon|midnight)|{_HOUR})(?: (?:tonight|today|tomorrow|this evening|in the \w+))*$", re.I)


def _clock(m: re.Match[str], said: str, now: datetime) -> datetime:
    """The next such time. "By 7" at noon is in the evening; "tomorrow at 8" is in the morning."""
    if m["noon"]:
        hour, minute, half = (12, 0, "p") if m["noon"].lower() == "noon" else (12, 0, "a")
    else:
        hour = _HOURS.get(m["h"].lower()) or int(m["h"])
        minute = int(m["m"] or _MINUTES.get((m["mw"] or "").lower(), 0))
        if past := (m["half"] or "").lower():
            hour, minute = (hour, 30) if past.startswith("half") else (hour, 15) if past.endswith("past") else (hour - 1 or 12, 45)
        half = (m["ap"] or "")[:1].lower()
    how = said.casefold()
    if not half and hour <= 12:
        half = "p" if re.search(r"\btonight|\bevening|\bafternoon", how) else "a" if "morning" in how else ""
    hour, minute = min(hour, 23), min(minute, 59)
    day = now.replace(second=0, microsecond=0) + timedelta(days=1 if "tomorrow" in how else 0)
    if half or hour > 12 or hour == 0:
        at = day.replace(hour=hour % 12 + (12 if half == "p" else 0) if half else hour, minute=minute)
        return at if at > now or "today" in how else at + timedelta(days=1)
    if "tomorrow" in how:
        return day.replace(hour=hour + 12 if hour < 7 else hour, minute=minute)
    at = day.replace(hour=hour % 12, minute=minute)
    while at <= now:
        at += timedelta(hours=12)
    return at


@dataclass(frozen=True)
class Trip:
    to: str = ""                    # empty: not said
    start: str = ""                 # empty: from home
    mode: str = DRIVE
    depart: datetime | None = None
    arrive: datetime | None = None
    leaving: bool = False           # "when should I leave"
    again: bool = False             # "how far is it": only somebody who asked before means a way
    which: bool = False             # "to the doctor", and no such place is saved: the person is asked for its name


def _mode(said: str) -> str | None:
    return next((mode for mode, words in _MODES if re.search(rf"\b(?:{words})\b", said, re.I)), None)


def _timed(trip: Trip, said: str, now: datetime) -> Trip:
    if (m := _WHEN.search(said)) is None:
        return trip
    at, how = _clock(m, said, now), m["how"].lower()
    arrives = trip.leaving or re.match(r"arriv|be there|get there|make it|there|by|before|for", how) is not None
    return replace(trip, arrive=at, depart=None) if arrives else replace(trip, depart=at, arrive=None)


def _said(text: str) -> str:
    return _LEAD.sub("", " ".join(text.replace("’", "'").split())).strip(" .?!,")


def _place(to: str, places: list[SavedPlace], sure: bool) -> str:
    """"yes", "no", or "which" for a place that is called by what it is ("the doctor") and is not saved."""
    to = to.strip(" ,")
    if not to or len(to) > 120 or meant(places, to):
        return "yes" if to and len(to) <= 120 else "no"
    if _NEVER.match(to) or _UNITS.search(to):
        return "no"
    if re.match(r"(?:the |my |an? )?[A-Z\d]", to) or _KNOWN.match(to) or re.search(r"\w in \w", to) or re.match(r"(?:the |my )?(?:nearest|closest) \w", to):
        return "yes"
    return "which" if _SOME.match(to) else "yes" if sure else "no"


def asks(text: str, places: list[SavedPlace] | None = None, now: datetime | None = None) -> Trip | None:
    """The way that the words ask for by themselves, or None. "How long to boil an egg" asks for none: what comes after "to" has to be a place.
    An empty `to` is "there", or no place at all: what was asked before says which, or the person is asked."""
    said, places, now = _said(text), places or [], now or datetime.now().astimezone()
    if pair := _BETWEEN_TWO.match(said):
        ends = pair["from"], pair["to"]
        if all(_place(e, places, False) == "yes" for e in ends) and any(meant(places, e) or _KNOWN.match(e) or _LANDMARK.search(e) or re.search(r"\w in [A-Z]", e) for e in ends):
            return _timed(Trip(ends[1].strip(), ends[0].strip(), _mode(said.replace(ends[0], "").replace(ends[1], "")) or DRIVE), said, now)
        return None
    leaving = _LEAVING.match(said) is not None
    if not leaving and _ASKS.match(said) is None:
        return None
    start = m["from"] if (m := _FROM.search(said)) else ""
    sure = bool(start) or re.search(r"\b(?:drive|walk|ride|commute|trip)\b", said, re.I) is not None
    if m := _HOW_FAR.match(said):
        to, sure = m["to"], True
    elif m := _REACH.search(said):
        to, start, sure = m["to"] or m["to2"], m["from"] or start, True
    elif m := _TO.search(said):
        to, sure = m["to"], sure or m["go"] is not None or said.casefold().startswith("how far")
    elif _HOMEWARD.search(said):
        to = "home"
    elif leaving and (m := re.search(rf"\bfor (?P<to>(?!an? \d|\d).+?){_STOP}", said, re.I)) and _place(m["to"], places, False) == "yes":
        to = m["to"]
    else:
        to = ""
    to = re.sub(r",? (?:on time|in time|please)$", "", to.strip(" ,"), flags=re.I)
    there = _THERE.match(to) is not None
    if not to or there:
        mode, again = _mode(said) or "", (_AGAIN.match(said) is not None or there) and re.search(r"\bthere\b", said, re.I) is None
        if not (there or again or _bare_question(said) and (mode or leaving and _WHEN.search(said))):
            return None
        return _timed(Trip("", start.strip(" ,"), mode, leaving=leaving, again=again), said, now)
    if (kind := _place(to, places, sure)) == "no" or start and _place(start, places, True) == "no":
        return None
    mode = _mode(said.replace(to, "").replace(start, "") if start else said.replace(to, "")) or DRIVE
    return _timed(Trip(to, start.strip(" ,"), mode, leaving=leaving, which=kind == "which"), said, now)


def _bare_question(said: str) -> bool:
    """Nothing in the words but a mode, a time and what belongs to such a question: "how long by transit", "what about walking"."""
    left = _WHEN.sub(" ", said)
    for _, words in _MODES:
        left = re.sub(rf"\b(?:{words})\b", " ", left, flags=re.I)
    left = re.sub(r"\b(?:tonight|tomorrow|this (?:morning|afternoon|evening)|in the (?:morning|evening))\b", " ", left, flags=re.I)
    return all(w.strip(",.?!").casefold() in _FILLER for w in left.split() if w.strip(",.?!"))


# ── what was asked before ────────────────────────────────────────────────────

HELD_S, HELD_MOST = 1800.0, 100


@dataclass(frozen=True)
class Held:
    trip: Trip
    start: End | None = None
    to: End | None = None
    others: tuple[End, ...] = ()
    asked: str = ""                 # what the last answer asked for: "time", "place" or "which"
    aloud: bool = False
    last: bool = True               # nothing else was talked about since: only then "the other one" and "at three" can mean a way
    at: float = field(default_factory=time.monotonic)
    epoch: int = field(default_factory=epoch.now)


def _all(app) -> dict[tuple, Held]:
    found = getattr(app.state, "ways_held", None)
    if found is None:
        found = app.state.ways_held = {}
    return found


def _before(app, session: str | None, aloud: bool) -> Held | None:
    """What this conversation asked last, or for a new spoken session the one before it. Not after half an hour, and not after the person
    had something forgotten."""
    tenant, now = tenancy.current_tenant(), epoch.now()
    good = {key: h for key, h in _all(app).items() if key[0] == tenant and time.monotonic() - h.at < HELD_S and h.epoch == now}
    if (held := good.get((tenant, session))) is not None or not aloud:
        return held
    latest = max((h for h in good.values() if h.aloud), key=lambda h: h.at, default=None)
    return replace(latest, last=False) if latest is not None else None


def _hold(app, session: str | None, held: Held) -> None:
    if not session:
        return
    every = _all(app)
    for key in [k for k, v in every.items() if time.monotonic() - v.at >= HELD_S]:
        del every[key]
    every.pop(key := (tenancy.current_tenant(), session), None)
    every[key] = held
    while len(every) > HELD_MOST:
        del every[next(iter(every))]


def _named(said: str) -> bool:
    """Words that are a place and nothing else, for somebody who was just asked for one."""
    if not said or len(said.split()) > 7 or _NEVER.match(said) or re.match(r"(?:never|no|nope|yes|yeah|stop|cancel|thanks?|okay|nothing|nowhere|forget|sure|what|who|how|why|when|is|can|do)\b", said, re.I):
        return False
    return bool(_KNOWN.match(said) or re.search(r"\w in [A-Z]", said) or all(w[:1].isupper() or w in ("of", "the", "and", "in") for w in said.split()))


def goes_on(text: str, held: Held, places: list[SavedPlace], now: datetime) -> Held | None:
    """The question of before with what these words change of it, or None when they are about something else. How far the other places are
    was worked out for one start and one way of going, so it goes when either changes."""
    new = _changed(text, held, places, now)
    if new is None or (new.trip.mode, new.start) == (held.trip.mode, held.start):
        return new
    return replace(new, to=replace(new.to, road_km=None) if new.to is not None else None, others=tuple(replace(o, road_km=None) for o in new.others))


def _changed(text: str, held: Held, places: list[SavedPlace], now: datetime) -> Held | None:
    said, trip, own = _said(text), held.trip, asks(text, places, now)
    if own is not None and own.to:
        return None                     # a question with a place of its own
    if held.last and held.asked == "time" and (m := _ALONE.match(said)):
        return replace(held, trip=replace(trip, arrive=_clock(m, said, now), depart=None, leaving=True), asked="")
    if held.last and held.asked in ("which", "place") and (len(meant(places, said)) == 1 or held.asked == "place" and _named(said)):
        return replace(held, trip=replace(trip, to=said, which=False), to=None, others=(), asked="")
    if held.last and _OTHER.match(said) and (held.to is not None or held.others):
        if not held.others:
            return replace(held, asked="no_other")
        first, *rest = held.others
        return replace(held, to=first, others=(*rest, held.to), trip=replace(trip, to="", which=False), asked="")
    if held.last and (m := _INSTEAD.match(said)):
        where, how = m["where"].strip(" ,"), m["how"].casefold()
        if _place(where, places, True) == "yes" and not _THERE.match(where):
            new = _timed(replace(trip, mode=_mode(said.replace(where, "")) or trip.mode), said, now)
            return replace(held, trip=replace(new, start=where), start=None) if "from" in how else replace(held, trip=replace(new, to=where, which=False), to=None, others=(), asked="")
        return None
    mode = _mode(said)
    if own is None and not (_bare_question(said) and (mode or held.last and _WHEN.search(said)) and re.match(r"(?:and|or|so|what|how|if|when|is|can|could|would|by|on|i|we|walk|driv|cycl|bik|tak)", said, re.I)):
        return None
    new = _timed(replace(trip, mode=mode or trip.mode, leaving=own.leaving if own else False), said, now)
    if own is not None and own.start:
        return replace(held, trip=replace(new, start=own.start), start=None, asked="")
    return replace(held, trip=new, asked="")


# ── in words ─────────────────────────────────────────────────────────────────

def _whole(n: float) -> int:
    return int(n + 0.5)


def said_minutes(n: int) -> str:
    if n < 60:
        return f"{n} {form(n, 'minute')}"
    h, m = divmod(n, 60)
    return ("an hour" if h == 1 else f"{h} hours") + (f" and {m} {form(m, 'minute')}" if m else "")


def said_kilometres(km: float) -> str:
    n = f"{km:.1f}".removesuffix(".0") if km < 2 else str(_whole(km))
    return f"{n} kilometre{'' if n == '1' else 's'}"


def said_clock(at: datetime, *, half: bool = False) -> str:
    return f"{at.hour % 12 or 12}{f':{at.minute:02d}' if at.minute else ''}{(' AM' if at.hour < 12 else ' PM') if half else ''}"


def said_name(name: str) -> str:
    """A name as it can be said: no signs, postcodes or addresses of pages, and no point that would end the sentence."""
    name = re.sub(r"\([^)]*\)|https?://\S+|\b[A-Z]\d[A-Z] ?\d[A-Z]\d\b", " ", name.split(" | ")[0])
    name = re.sub(r"\bKm\b", "Kilometres", name.replace("&", " and ").replace("+", " and "))
    return " ".join(maps.for_the_ear(re.sub(r"[^\w\s.,'’-]", " ", name)).strip(" ,.-").split()[:9]) or "that place"


def _to(e: Estimate) -> str:
    to = e.destination
    if to.name == HOME:
        return "home"
    name = said_name(to.name)
    return f"to {name}" + (f" in {said_name(to.area)}" if to.area and to.area.casefold() not in to.name.casefold() and len(name.split()) < 4 else "")


def _from(e: Estimate) -> str:
    return f"from {said_name(e.origin.label)}"


def line(e: Estimate, *, leaving: bool = False, again: bool = False) -> str:
    """At most two sentences, from the fields of the Estimate only: the time, the place, how far, and one thing more. `again`: the question
    went on from an answer that named the other places already."""
    if e.status == "degraded":
        return f"It's about {said_kilometres(e.distance_km)} in a straight line {_to(e)} {_from(e)}. I couldn't get a travel time right now."
    how, takes = _BY[e.mode] + (" with traffic" if e.traffic == "heavier" else ""), said_minutes(e.duration_min)
    day = ""
    if leaving and e.arrive_at.date() != e.computed_at.date():
        day = " tomorrow" if (e.arrive_at.date() - e.computed_at.date()).days == 1 else ""
    if leaving and e.depart_at < e.computed_at:
        return f"It's about {takes} {how} {_to(e)} {_from(e)}. That's too long to get there by {said_clock(e.arrive_at)}."
    if leaving:
        return f"Leave around {said_clock(e.depart_at)} to get there by {said_clock(e.arrive_at)}{day}. It's about {takes} {how} {_to(e)} {_from(e)}."
    later = f" if you leave at {said_clock(e.depart_at, half=True)}" if (e.depart_at - e.computed_at) > timedelta(minutes=2) else ""
    first = f"It's about {takes} {how} {_to(e)} {_from(e)}{later}, around {said_kilometres(e.distance_km)}."
    other = next((a for a in e.alternatives if a.distance_km is not None), None)
    if not again and other is not None and other.distance_km >= e.distance_km:
        return f"{first} That's the closest one, and there's another about {said_kilometres(other.distance_km)} away."
    if not again and other is None and e.alternatives:
        return f"{first} There are others as well."
    if e.traffic != "heavier":
        return first
    return f"{first} That's {'much' if e.duration_min >= 1.5 * e.duration_typical_min else 'a bit'} longer than usual."


def _more(e: Estimate) -> str:
    """For the eye, under the way: the same facts, and those that the voice leaves out."""
    if e.status == "degraded":
        return "In a straight line. Google Maps gave no travel time."
    out = [f"{said_minutes(e.duration_min).capitalize()} {_BY[e.mode]}, {said_kilometres(e.distance_km)}."]
    if e.duration_typical_min is not None:
        out.append(f"Usually {said_minutes(e.duration_typical_min)}: " + {"heavier": "more traffic than usual.", "lighter": "less traffic than usual."}.get(e.traffic, "the traffic is normal."))
    out.append(f"Leave at {said_clock(e.depart_at, half=True)}, there by {said_clock(e.arrive_at, half=True)}.")
    return " ".join(out)


def _plain(text: str) -> maps.Answer:
    return maps.Answer(text, None, text, None)


def shown(found: Found, words: str, *, leaving: bool = False, again: bool = False) -> maps.Answer:
    """The answer with a way in it. `words`: what the person called the place, which is all that may be written down beside the ids."""
    e, start, to = found.estimate, found.start, found.to
    told = line(e, leaving=leaving, again=again)
    for n, sentence in enumerate(re.split(r"(?<=\.) (?=[A-Z])", told)):       # each by itself: an interruption can leave one of them
        kept.mark(sentence, KEPT if n == 0 else "")
    called = re.sub(r"^my ", "your ", words or "the place", flags=re.I)
    ends = [(to, e.destination.name, e.distance_km), *((o, a.name, a.distance_km) for o, a in zip(found.others, e.alternatives, strict=True))]
    items = [answer_blocks.MapPlace(id=o.id, title=name, url=url, km=km) for o, name, km in ends if (url := travel.link(o, e.mode, start)) is not None]
    title = f"{e.origin.label[:1].upper()}{e.origin.label[1:]} to {e.destination.name}"
    links = [answer_blocks.MapPlace(id=o.id, title=f"Place {n}" if n > 1 else "Open the way in Google Maps", url=url) for n, (o, _, _) in enumerate(ends, 1)
             if (url := travel.link(o, e.mode, called=called)) is not None]
    return maps.Answer(text=f"{told}\n\n{maps.NAME}", block=answer_blocks.MapPlaces(title=title, about=_more(e), note=maps.NOTICE, items=items),
                       kept=KEPT, kept_block=answer_blocks.MapPlaces(title=f"The way to {called}", note="Google's rules let me keep only the links.", items=links))


def _missing(found: Found, trip: Trip) -> str:
    """The line for an answer without a way."""
    e, to = found.estimate, re.sub(r"^my ", "your ", trip.to, flags=re.I)
    if e.status == "no_home":
        return NO_HOME
    if e.status == "not_found":
        name, area = travel.parted(re.sub(r"^my ", "your ", trip.start, flags=re.I) if found.why == "start" else to)
        name = f"{'an' if name[:1].casefold() in 'aeiou' else 'a'} {name}" if len(name.split()) == 1 and area else name
        return f"I couldn't find {name}{f' in {area}' if area else ''}. Did you mean somewhere else?"
    if e.status == "needs_choice":
        if e.alternatives:
            return f"You saved {len(e.alternatives)} of those: {' and '.join(said_name(a.name) for a in e.alternatives)}. Which one do you mean?"
        if found.why == "same_place":
            return SAME
        return f"I don't know where {to if to.startswith('your ') else 'your ' + re.sub(r'^the ', '', to)} is. You can add it in settings."
    return NOT_NOW.get(found.why, "I can't look up ways right now.")


# ── the way in ───────────────────────────────────────────────────────────────

async def told(app, text: str, session: str | None = None, *, aloud: bool = False) -> maps.Answer | None:
    """`session`: the conversation, so that the next question can go on from this one. `aloud`: it is a spoken one."""
    if not on(app):
        return None
    try:
        return await _told(app, text, session, aloud)
    except Exception as exc:  # noqa: BLE001 - whoever asked goes on as before
        log.warning("maps: a way was not told error=%s", type(exc).__name__)
        return None


async def _told(app, text: str, session: str | None, aloud: bool) -> maps.Answer | None:
    said, before = _said(text), _before(app, session, aloud)
    how = _BY_WHAT.search(said) is not None and _bare_question(said) and re.match(r"(?:and|or|what|how|if)\b", said, re.I) is not None       # "what about by bus?" is about a way, also when nobody knows which
    hello = _HI.sub("", " ".join(text.replace("’", "'").split())).strip(" .?!")
    about_a_place, about_all = _ADDRESS.match(hello), _LIST.match(hello)
    if before is None and about_a_place is None and about_all is None and not (how or _ASKS.match(said) or _LEAVING.match(said) or _BETWEEN_TWO.match(said)):
        return None                     # nearly every sentence ends here: nothing was read
    places, now = await SavedPlaces.for_app(app).all(), assembled.now_of(app)
    if about_all is not None:
        return _plain(f"You saved {', '.join(p.label for p in places)}." if places else "You have not saved a place yet. You can under Account, Home and favourite places.")
    if about_a_place is not None:
        words = about_a_place["a"] or about_a_place["d"] or about_a_place["b"] or about_a_place["c"] or "home"
        if saved := meant(places, words):
            return _plain(" ".join(f"{'Your home address is' if p.kind == HOME else f'{p.label} is at'} {p.address}." for p in saved[:3]))
        return _plain(NO_HOME) if re.fullmatch(r"home|house", words, re.I) else None
    held = goes_on(text, before, places, now) if before is not None else None
    if held is None:
        if (trip := asks(text, places, now)) is None and how:
            trip = Trip(mode=_mode(said) or DRIVE)
        if trip is None or trip.again:
            if before is not None and before.last:          # so it is of this conversation
                _all(app)[(tenancy.current_tenant(), session)] = replace(before, last=False)
            return None
        held = Held(trip)
    trip = replace(held.trip, mode=held.trip.mode or DRIVE)
    held = replace(held, trip=trip, aloud=aloud, last=True)

    def ask_back(asked: str, words: str) -> maps.Answer:
        _hold(app, session, replace(held, asked=asked, at=time.monotonic(), epoch=epoch.now()))
        return _plain(words)
    if held.asked == "no_other":
        return ask_back("place", "I found only that one. Tell me another place, and I'll look it up.")
    for end in ("to", "start"):                 # "... to the old harbour my knee hurts": only the place goes to the map, and when it cannot be told where it ends, they are asked
        if (words := getattr(trip, end)) and (sure := outgoing.place(words)) != words.strip():
            trip = replace(trip, **{end: sure, "which": trip.which and bool(sure)})
            if not sure and not (end == "to" and held.to is not None):
                return ask_back("place", WHERE_TO)
    held = replace(held, trip=trip)
    if trip.which:
        return ask_back("which", f"I don't know which place you mean by {re.sub(r'^my ', 'your ', trip.to, flags=re.I)}. Say its name, or add it in settings.")
    if not trip.to and held.to is None:
        return ask_back("place", WHERE_TO)
    if trip.leaving and trip.arrive is None:
        return ask_back("time", BY_WHEN)
    _hold(app, session, replace(held, at=time.monotonic(), epoch=epoch.now()))       # before anything is looked up: an answer that is cut off can be asked about
    began = epoch.now()
    found = await travel.find(app, held.to or trip.to, held.start or trip.start or HOME, trip.mode, trip.depart, trip.arrive, others=held.others)
    if began == epoch.now():
        _hold(app, session, Held(trip, found.start, found.to or held.to, found.others or held.others, asked={"needs_choice": "which", "not_found": "place"}.get(found.estimate.status, ""), aloud=aloud, epoch=began))
    log.info("maps: travel status=%s mode=%s others=%d", found.estimate.status, trip.mode, len(found.others))
    if found.estimate.status not in ("ok", "degraded"):
        return _plain(_missing(found, trip))
    return shown(found, trip.to, leaving=trip.arrive is not None, again=held.to is not None)


def spoken(answer: maps.Answer) -> str:
    return answer.text.split("\n\n", 1)[0]


async def way_to(app, place: SavedPlace) -> tuple[str | None, str, str | None]:
    """For the list of places: (how long the way from home takes, the address that opens it, why there is no time)."""
    lives = next((p for p in await SavedPlaces.for_app(app).all() if p.kind == HOME), None)
    url = travel.link(travel.of_saved(place)) or "https://www.google.com/maps/dir/?api=1&travelmode=driving"
    if lives is None or lives.id == place.id:
        return None, url, "no_home"
    if (why := await google_maps.state(app)) is not None:
        return None, url, why
    if (found := await travel.way(app, lives.waypoint(), place.waypoint())) is None:
        return None, url, "nothing"
    return f"About {said_minutes(travel.minutes(found[0]))} by car from home with the traffic now, {said_kilometres(found[1] / 1000)}.", url, None
