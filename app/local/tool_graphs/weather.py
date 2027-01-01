"""The weather's graph (VOX-TLS-015). Rules only, no model.

    understand   the place and the days in the question. No place: where the person lives, from the town they
                 set for the brief, the one in their profile, or a remembered "I live in ..."; else `ask`
    ask          "For which town or city?"
    do           weather.forecast, from its tool server (app/local/connectors/servers/weather_server.py)
    check        no place of that name: "London Ontario" is tried again as London in Ontario, then in the
                 last two words, and then it says that it knows no such place
    say          the forecast. A question about rain or an umbrella is answered first, and a question about
                 one day hears only that day
"""
from __future__ import annotations

import json
import re

from app.local import cards, outgoing
from app.local.chief_of_staff.store import ChiefStore
from app.local.connectors import executor as connectors
from app.local.memory_store.store import MemoryStore
from app.local.people import People
from app.local.places import saved
from app.local.places import weather as google
from app.local.pre_router import of_a_season
from app.local.tool_graphs.shape import ASK, CHECK, DO, END, SAY, UNDERSTAND, Graph, Talk
from app.local.tools import builtin
from app.local.tools.runtime import ToolOutcome

ROUTE = "weather"
AT_HOME = "your home"
WHICH_PLACE = "For which town or city?"
NO_SUCH_PLACE = "I don't know a place by that name. Try it with its region, like Paris, Ontario."
LATE = "I couldn't get the weather in time."
MAX_TRIES = 3

_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_WET = r"(?:rain|snow|drizzle|storm|pour)(?:ing|y)?"
_LEAD = r"^\s*(?:(?:hey\ vox|vox|ok|okay|so|and|please|tell\ me|do\ you\ know)[\s,]+)*"     # also read as VERBOSE
_ASKED = re.compile(_LEAD + rf"""(?:
      (?:what(?:'s|\ is|\ will)?|how(?:'s|\ is|\ will)?)\ (?:the\ )?(?:weather|forecast)\b(?!\ (?:station|app|like\ on\ mars))
    | what(?:'s|\ is)\ it\ like\ (?:outside|out)\b
    | (?:the\ )?(?:weather|forecast)\ (?:in|for|at|today|tomorrow|this|next|on)\b
    | (?:what(?:'s|\ is)\ )?the\ temperature\ (?:in|at|outside|out|today|tomorrow)\b
    | what(?:'s|\ is)\ the\ temperature$
    | how\ (?:cold|hot|warm|windy|sunny|wet)\ (?:is|will)\ it\b
    | (?:is|will)\ it\ (?:be\ |going\ to\ (?:be\ )?|gonna\ (?:be\ )?)?(?:{_WET}|cold|hot|warm|sunny|windy|cloudy|freezing|nice)
      (?=\ *(?:$|,|outside|out\b|today|tonight|tomorrow|later|this|next|on|in|at|for|over|or|and|enough|there|right|now))
    | (?:do|will|should)\ i\ (?:need|bring|take|wear)\ (?:an?\ |my\ )?(?:umbrella|rain\ ?coat|coat|jacket)\b
    )""", re.IGNORECASE | re.VERBOSE)
_SHORT = re.compile(r"^\s*(?P<place>[^\W\d_][\w .,'\-]{1,60}?)(?:'s)? (?:weather|forecast)\b(?P<rest>.*)$", re.IGNORECASE)
_PAST = re.compile(r"\b(?:yesterday|last (?:night|week|month|year)|ago|was)\b", re.IGNORECASE)
_WHEN = re.compile(rf"\b(?:(?:right )?now|today|tonight|tomorrow(?: (?:morning|afternoon|evening|night))?|(?:this|the|next|coming|on|for)"
                   rf"(?: (?:the|this|next|coming))* (?:week(?:end)?|morning|afternoon|evening|few days|{_DAY})|weekend|{_DAY})\b", re.IGNORECASE)
_PLACE = re.compile(r"\b(?:in|at|for|near|around|over)\s+(?:the\s+(?=\w))?(?P<place>[^\W\d_][\w .,'\-]*)$", re.IGNORECASE)
_HERE = frozenset({"here", "town", "outside", "out", "my area", "area", "my town", "my city", "home", "it", "that", "general"})
_UMBRELLA = re.compile(rf"\b(?:{_WET}|umbrella|rain ?coat)\b", re.IGNORECASE)
_CHANCE = re.compile(r"(\d+)% chance")
_LIVES_IN = re.compile(r"\b(?:live|living|lives|home is|moved) (?:in|to)\s+(?P<place>[^\W\d_][\w .,'\-]*)$", re.IGNORECASE)


def _named(text: str) -> str | None:
    """A place as the record allows it, or None."""
    place = " ".join(text.split()).strip(" .,'-")
    place = re.sub(r"\s+(?:please|then|like|today|be|and)$", "", place, flags=re.IGNORECASE)
    return place if place and place.lower() not in _HERE and len(place) <= 100 else None


def match(_app, text: str) -> dict | None:
    """{"when", and "place" when one was named}; None when it is no question about weather to come."""
    said = " ".join(text.replace("’", "'").split()).rstrip(" ?.!")
    if _PAST.search(said) or of_a_season(said):
        return None
    short = None if _ASKED.match(said) else _SHORT.match(re.sub(_LEAD, "", said, flags=re.IGNORECASE))
    if short is None and not _ASKED.match(said):
        return None
    days = [m.group(0).lower() for m in _WHEN.finditer(said)]
    without = " ".join(_WHEN.sub(" ", said).split())
    if short is not None:
        # "Paris weather tomorrow": up to three words that are nothing but a place.
        place = _WHEN.sub(" ", short.group("place"))
        if len(place.split()) > 3 or re.search(r"\b(?:the|a|an|my|what|how|about|good|bad|nice|cold|hot|is|like)\b", place, re.IGNORECASE):
            return None
    else:
        place = m.group("place") if (m := _PLACE.search(without)) else ""
    named = _named(place)
    sure = outgoing.place(named) if named else ""           # "... in Lisbon I feel so tired": only Lisbon goes to the forecast
    return {"when": _when(days), "wet": _UMBRELLA.search(said) is not None, **({"place": sure} if sure else {"unclear": True} if named else {})}


def _when(days: list[str]) -> str:
    """today, tomorrow, week, weekend, or the name of a day."""
    said = " ".join(days)
    if "tomorrow" in said:
        return "tomorrow"
    if "weekend" in said:
        return "weekend"
    if day := re.search(_DAY, said):
        return day.group(0)
    return "week" if re.search(r"week|few days", said) else "today"


def answers(text: str) -> bool:
    """Words that can only be a place: a few of them, and no question."""
    words = text.strip().rstrip(".!").split()
    return (0 < len(words) <= 6 and "?" not in text and _place_alone(text) is not None
            and re.match(r"(?:no|nope|never|cancel|forget|stop|what|who|how|why|when|where|is|are|can|do|set|remind|thanks|thank)\b",
                         text.strip(), re.IGNORECASE) is None)


def _place_alone(text: str) -> str | None:
    said = re.sub(r"^\s*(?:(?:i live|i'm|i am|it's|for|in|at|near|please|um|uh)[\s,]+)*", "", text.replace("’", "'"), flags=re.IGNORECASE)
    named = _named(said.strip().rstrip(".!"))
    return named if named and re.fullmatch(r"[^\W\d_][\w .,'\-]*", named) else None


async def _home(app) -> str | None:
    """Where the person lives, as they said it themselves."""
    if place := (await ChiefStore.for_app(app).settings()).place:
        return place
    if (person := await People.for_app(app).read()) is not None and person.lives_in:
        return person.lives_in
    for item in await MemoryStore.for_app(app).stated_facts("lives in"):
        if item.subject in ("i", "me", "we") and (m := _LIVES_IN.search(item.content.rstrip(" ."))):
            return _named(m.group("place"))
    return None


home_of = _home         # for whoever else needs the place: one way of knowing it (app/local/assembled.py)


async def understand(talk: Talk) -> str:
    if talk.args.pop("unclear", False) and not talk.asked:
        return ASK                              # where the place ends cannot be told: rather a question than a guess
    if talk.asked and not talk.args.get("place"):
        talk.args["place"] = _place_alone(talk.words)
    place = talk.args.get("place") or await _home(talk.app) or (AT_HOME if await saved.home(talk.app) is not None else None)
    if place is None:
        return ASK
    talk.args["at_home"] = not talk.args.get("place")
    talk.args["place"] = place
    return DO


async def ask(talk: Talk) -> str:
    talk.args.pop("place", None)
    talk.said, talk.waits = [WHICH_PLACE], True
    return END


def _other_ways(place: str) -> list[str]:
    """How else a place can be meant: its last word, then its last two, as the region."""
    if "," in place:
        return [place]
    words = place.split()
    return [place, *(f"{' '.join(words[:-n])}, {' '.join(words[-n:])}" for n in (1, 2) if len(words) > n)]


async def do(talk: Talk) -> str:
    place = _other_ways(talk.args["place"])[talk.tries]
    talk.tries += 1
    when = talk.args["when"]
    if (found := await google.report(talk.app, None if talk.args.get("at_home") else place, when, talk.ctx)) is not None:
        talk.outcome = found
        return CHECK
    if place == AT_HOME:                # only their address is known, and that goes to no other source
        return ASK
    talk.outcome = await connectors.run(
        talk.app, builtin.WEATHER, {"place": place, "period": when if when in ("today", "tomorrow") else "week"}, talk.ctx)
    return CHECK


async def check(talk: Talk) -> str:
    unknown = talk.outcome.error_code == "no_such_place"
    return DO if unknown and talk.tries < min(MAX_TRIES, len(_other_ways(talk.args["place"]))) else SAY


async def say(talk: Talk) -> str:
    out = talk.outcome
    if not out.executed:
        talk.said = [NO_SUCH_PLACE if out.error_code == "no_such_place" else out.line]
        return END
    summary = out.result["summary"]
    when = talk.args["when"]
    said = len(talk.said)
    if when not in ("today", "tomorrow", "week"):
        summary = _only(summary, ("saturday", "sunday") if when == "weekend" else (when,)) or summary
    if talk.args.get("wet") and when != "week" and (chances := [int(n) for n in _CHANCE.findall(summary)] or [0]):
        most = max(chances)
        talk.said.append("Yes, that looks likely." if most >= 60 else "It might." if most >= 30 else "Probably not.")
    if (shown := card_of(out, when, " ".join(talk.said[said:]))) is not None:
        cards.show(shown, talk.app)
    talk.said.append(summary)
    return END


def card_of(out: ToolOutcome, when: str = "today", note: str = "") -> cards.Weather | None:
    """The numbers of a forecast, of the days that were asked about. None from a server that gives none."""
    try:
        found = json.loads(out.result.get("forecast") or "")
        days = [cards.WeatherDay(**d) for d in found["days"]]
        named = ("saturday", "sunday") if when == "weekend" else (when,)
        only = [d for d in days if f"{d.day:%A}".lower() in named] if when not in ("today", "tomorrow", "week") else days
        return cards.Weather(place=found["place"], now=found.get("now") if days == only else None, sky=found.get("sky") if days == only else None,
                             days=only or days, source=out.result["source"], note=note or None)
    except (ValueError, KeyError, TypeError):
        return None


def _only(summary: str, days: tuple[str, ...]) -> str | None:
    """The sentences of a week's forecast that are about these days, with the place from its first one."""
    found = [m.group(0) for day in days if (m := re.search(rf"\b{day}: [^.]*\.", summary, re.IGNORECASE))]
    place = re.match(r"It's -?\d+ degrees? in (?P<place>.+?) now, ", summary)
    if not found:
        return None
    first = found[0].replace(":", f" in {place.group('place')}:", 1) if place else found[0]
    return " ".join([first, *found[1:]])


GRAPH = Graph(route=ROUTE, tools=(builtin.WEATHER,), asks=match, answers=answers, late=LATE,
              steps={UNDERSTAND: understand, ASK: ask, DO: do, CHECK: check, SAY: say})
