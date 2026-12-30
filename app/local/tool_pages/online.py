"""The tools that ask somebody on the internet."""
from __future__ import annotations

import time
from urllib.parse import urlsplit

from app.local.cards import Note
from app.local.chief_of_staff.store import ChiefStore
from app.local.connectors import executor
from app.local.people import People
from app.local.places import maps
from app.local.places.saved import HOME, SavedPlaces
from app.local.tool_graphs import weather as weather_graph
from app.local.tool_graphs import web_search as search_graph
from app.local.tool_pages.contracts import (
    Connection,
    Example,
    Now,
    Profile,
    Setting,
    Verified,
    used,
)
from app.local.tools import builtin, google_maps, runtime, searxncrawl, web_search
from app.local.tools.runtime import CallContext, ToolOutcome

_NOBODY = CallContext(session_id=None, turn_id=None)
_TOWER = "Height of the CN Tower"
_PAGE = "https://example.com/"


def host(address: str) -> str:
    return urlsplit(address).netloc.rpartition("@")[2]


async def _weather_settings(app) -> list[Setting]:
    env = getattr(app.state.settings, "connector_env", None) or {}
    return [Setting("Provider", env.get("VOXSCRIBE_WEATHER_PROVIDER") or None, "VOXSCRIBE_WEATHER_PROVIDER", ("open-meteo",)),
            Setting("Your town, when you name none", await _town(app))]


async def _town(app) -> str | None:
    return (await ChiefStore.for_app(app).settings()).place or getattr(await People.for_app(app).read(), "lives_in", None)


async def _weather_now(app) -> list[Now]:
    town = await _town(app)
    if not town:
        return [Now("Where you live", Note(text=""), "Set your town on the Account page to see its weather here.")]
    out = await executor.run(app, builtin.WEATHER, {"place": town, "period": "today"}, _NOBODY)
    return [Now(town, weather_graph.card_of(out) or Note(text=out.line) if out.executed else None, "There is no weather for it.", out.error_code)]


async def _ask_the_weather(app) -> list[Verified]:
    call = executor.run(app, builtin.WEATHER, {"place": "Toronto", "period": "today"}, _NOBODY)
    return [await used("Weather", call, lambda out: out.line)]


async def _maps_settings(app) -> list[Setting]:
    places = await SavedPlaces.for_app(app).all()
    return [Setting("Home address", "Saved" if any(p.kind == HOME for p in places) else None), Setting("Saved places", str(len(places)) if places else None), Setting("Your town", await _town(app)),
            Setting("Ways this month", f"{await google_maps.ways_this_month(app):,} of {google_maps.WAYS_A_MONTH:,}"), Setting("Searches today", f"{await google_maps.used_today(app)} of {google_maps.A_DAY}")]


async def _ask_the_map(app) -> list[Verified]:
    async def call() -> ToolOutcome:
        return (await maps.search(app, google_maps.A_CHECK, None, 5_000))[0]
    return [await used("Google Maps", call(), lambda out: f"{out.result['result_count']} places")]


def _search_connection(_app) -> Connection:
    return Connection("mcp", "http", "searxNcrawl, which asks SearXNG", host(searxncrawl.address()), "Public search engines, through your own SearXNG", "somebody_else")


async def _search_settings(app) -> list[Setting]:
    return [Setting("SearXNG, which finds pages", host(web_search.address()), "VOXSCRIBE_SEARXNG_URL"),
            Setting("searxNcrawl, which searches and reads pages", host(searxncrawl.address()), "VOXSCRIBE_CRAWLER_URL"),
            Setting("How long an answer is waited for", f"{app.state.settings.voice_lookup_wait_s:g} seconds", "VOXSCRIBE_LOOKUP_WAIT_S")]


def _first(out: ToolOutcome) -> str:
    return out.result["text"].splitlines()[0].partition(". ")[2][:160] if out.result["result_count"] else "Nothing was found."


async def _search(app) -> list[Verified]:
    began = time.monotonic()
    there = await web_search.searxng_answers()
    parts = [Verified("SearXNG answers", there, None if there else "unreachable", host(web_search.address()) if there else None, int((time.monotonic() - began) * 1000))]
    began = time.monotonic()
    reads = await searxncrawl.read([_PAGE]) if await searxncrawl.is_reachable() else {}
    parts.append(Verified("searxNcrawl reads a page", bool(reads), None if reads else "unreachable", next(iter(reads.values()), "")[:80] or None, int((time.monotonic() - began) * 1000)))
    call = runtime.call(app, builtin.WEB_SEARCH, {"query": _TOWER}, _NOBODY, web_search.execute)
    return [*parts, await used("Web search", call, _first)]


PROFILES = (
    Profile("weather", {builtin.WEATHER: "Say the weather for a place"}, "Only the name of the place is sent.",
            (Example("What's the weather in Toronto?", icon="weather"), Example("Will it rain in Halifax tomorrow?", icon="weather")),
            connection=lambda _app: Connection("mcp", "stdio", "voxscribe-weather", None, "Open-Meteo", "engine"),
            settings=_weather_settings, steps=lambda: weather_graph.GRAPH.edges, now=_weather_now, verify=_ask_the_weather, asks="The weather in Toronto today",
            placeholder="Ask about the weather..."),
    Profile("google_maps", {google_maps.MAPS_SEARCH: "Find places near you", google_maps.MAPS_ROUTE: "Say how long a way takes, with the traffic", google_maps.MAPS_WEATHER: "Say the weather at your home"},
            "Vox sends what you look for, the time you want, and your town or an address you saved. It cannot see bookings. Google's rules let it keep only the links.",
            (Example("Show me Starbucks near me", icon="web"), Example("How long does it take to Kitchener?", icon="clock"), Example("Find a pharmacy near me", icon="web"),
             Example("How far is the airport from home?", icon="web"), Example("How long is the walk to the nearest train station?", icon="clock"),
             Example("A massage therapist within 5 km, free 4 to 8 pm", icon="web"), Example("What is my home address?", icon="person")),
            connection=lambda _app: Connection("mcp", "https", "Maps Experience agent tools", host(google_maps.ADDRESS), "Google Maps", "nobody"),
            settings=_maps_settings, verify=_ask_the_map, asks="A public library in Toronto", placeholder="Ask for a place near you..."),
    Profile("web_search", {builtin.WEB_SEARCH: "Look something up"},
            "Vox sends only the words to look up. SearXNG finds the pages and searxNcrawl reads them, both on the engine's own computer. It never signs in to a page for you.",
            (Example("Search the web for the latest version of Python", icon="web"), Example("Look up the height of the CN Tower", icon="web")),
            connection=_search_connection, settings=_search_settings, steps=lambda: search_graph.GRAPH.edges, verify=_search, asks=_TOWER,
            placeholder="Search the web..."),
)
