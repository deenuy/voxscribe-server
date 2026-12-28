"""What a tool's own page shows beside its entry in the list (VOX-CTL-006): how to use it (guide.py), how it is
connected and set, the steps it takes, how it has done lately, and a check that asks it for something real.

    about(app, tool_id)     everything but the check; it starts nothing and sends nothing
    check(app, tool_id)     one real call with a fixed, public question. It goes through the tool runtime, so the
                            network decision, the time limit and the audit row are those of any call

Nothing here holds a secret, an argument or a result of the person's: settings are the operator's, and the
sample of a check is the answer to the fixed question.
"""
from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from app.local.chief_of_staff.store import ChiefStore
from app.local.connectors import executor
from app.local.connectors.added import Added, AddedConnectors
from app.local.people import People
from app.local.tool_graphs import added as added_graph
from app.local.tool_graphs import guide
from app.local.tools import builtin, calc, firecrawl, listing, runtime, web_search
from app.local.tools.runtime import CallContext, ToolOutcome

MCP, BUILT_IN, HELPER, HTTP_API = "mcp", "built_in", "helper", "http_api"
STDIO, HTTP, HTTPS, SOCKET = "stdio", "http", "https", "socket"
DAYS = 7


@dataclass(frozen=True)
class Connection:
    type: str                       # mcp, built_in, helper (an app on the engine's machine) or http_api
    transport: str | None = None    # how it is reached; None inside the engine
    server: str | None = None       # what answers
    address: str | None = None      # host and port, never a path, a name or a key
    provider: str | None = None     # who the data comes from
    startedBy: str | None = None    # engine, somebody_else or nobody (it runs on the internet)


@dataclass(frozen=True)
class Setting:
    label: str
    value: str | None               # None: not set
    name: str | None = None         # the engine's setting; None for one that is changed in the app
    choices: tuple[str, ...] = ()


def _host(address: str) -> str:
    return urlsplit(address).netloc.rpartition("@")[2]


async def _added(app, tool_id: str) -> Added | None:
    return await AddedConnectors.for_app(app).one(tool_id.removeprefix("added-")) if tool_id.startswith("added-") else None


def connection(app, tool_id: str) -> Connection:
    if tool_id == "web_search":
        if web_search.provider() == "firecrawl":
            return Connection(MCP, HTTPS, "firecrawl-mcp-server", _host(firecrawl.ADDRESS), "Firecrawl", "nobody")
        return Connection(HTTP_API, HTTP, "SearXNG", _host(web_search.address()), "The search engines SearXNG is set up with",
                          "somebody_else")
    if tool_id == "weather":
        return Connection(MCP, STDIO, "voxscribe-weather", None, "Open-Meteo", "engine")
    if tool_id == "book_library":
        return Connection(MCP, HTTP, "Bookhound", _host(getattr(app.state.settings, "bookhound_url", "")), "Your own books",
                          "somebody_else")
    if tool_id == "apple-calendar-and-reminders":
        return Connection(HELPER, SOCKET, "The calendar helper app", None, "Apple Calendar and Reminders on that Mac", "somebody_else")
    return Connection(BUILT_IN)


async def settings(app, tool_id: str) -> list[Setting]:
    env = getattr(app.state.settings, "connector_env", None) or {}
    if tool_id == "weather":
        return [Setting("Provider", env.get("VOXSCRIBE_WEATHER_PROVIDER") or None, "VOXSCRIBE_WEATHER_PROVIDER", ("open-meteo",)),
                Setting("Your town, when you name none", (await ChiefStore.for_app(app).settings()).place
                        or getattr(await People.for_app(app).read(), "lives_in", None))]
    if tool_id == "web_search":
        found = [Setting("Provider", web_search.provider(), "VOXSCRIBE_SEARCH_PROVIDER", ("firecrawl", "searxng")),
                 Setting("How long an answer is waited for", f"{app.state.settings.voice_lookup_wait_s:g} seconds", "VOXSCRIBE_LOOKUP_WAIT_S")]
        if web_search.provider() == "searxng":
            found.append(Setting("Address", _host(web_search.address()), "VOX_SEARXNG_URL"))
        return found
    if tool_id == "book_library":
        return [Setting("Address", _host(app.state.settings.bookhound_url), "VOXSCRIBE_BOOKHOUND_URL")]
    return []


def steps(tool_id: str) -> Mapping[str, tuple[str, ...]]:
    """Each step of the tool's graph with the ones that may follow it; empty for a tool that answers in one call."""
    from app.local.tool_graphs import weather
    from app.local.tool_graphs import web_search as search

    graph = {"weather": weather.GRAPH, "web_search": search.GRAPH}.get(tool_id)
    return graph.edges if graph is not None else {}


async def lately(app, names: list[str], *, connector: str | None = None) -> dict[str, Any]:
    """The last week of the audit rows, which hold no word of what was asked."""
    async with app.state.store.pool.connection() as conn:
        calls, worked, typical = await (await conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE status = 'executed'),"
            " percentile_disc(0.5) WITHIN GROUP (ORDER BY duration_ms) FILTER (WHERE status = 'executed')"
            " FROM tool_calls WHERE tool = ANY(%s) AND called_at::timestamptz > now() - make_interval(days => %s)"
            " AND (%s::text IS NULL OR args->>'connector' = %s)",
            (names, DAYS, connector, connector))).fetchone()
        last = await (await conn.execute(
            "SELECT called_at::timestamptz, status, duration_ms, error_code FROM tool_calls WHERE tool = ANY(%s)"
            " AND (%s::text IS NULL OR args->>'connector' = %s) ORDER BY called_at DESC LIMIT 1", (names, connector, connector))).fetchone()
    return {"days": DAYS, "calls": calls, "worked": worked, "typicalMs": typical,
            "last": None if last is None else dict(zip(("at", "status", "durationMs", "errorCode"), last, strict=True))}


async def about(app, tool_id: str) -> dict[str, Any] | None:
    row = next((t for t in await listing.tools(app) if t["id"] == tool_id), None)
    if row is None:
        return None
    if (own := await _added(app, tool_id)) is not None:
        return {**row, "guide": await guide.guide(app, row, own.host),
                "connection": Connection(MCP, HTTP if own.local else HTTPS, None, own.host, own.title, "somebody_else" if own.local else "nobody"),
                "settings": [Setting("Tools the assistant may use", ", ".join(t.name for t in own.tools if t.enabled) or None)],
                "steps": [{"name": n, "next": list(after)} for n, after in _in_order(added_graph.GRAPH.edges)],
                "lately": await lately(app, [builtin.ADDED_CALL], connector=own.id), "checkAsks": None}
    reached = connection(app, tool_id)
    return {**row, "guide": await guide.guide(app, row, reached.provider), "connection": reached, "settings": await settings(app, tool_id),
            "steps": [{"name": name, "next": list(after)} for name, after in _in_order(steps(tool_id))],
            "lately": await lately(app, [a["name"] for a in row["actions"]]), "checkAsks": _ASKS.get(tool_id)}


def _in_order(edges: Mapping[str, tuple[str, ...]]) -> list[tuple[str, tuple[str, ...]]]:
    order = ("understand", "ask", "do", "check", "write", "say")
    return sorted(edges.items(), key=lambda e: order.index(e[0]) if e[0] in order else len(order))


# ── the check ────────────────────────────────────────────────────────────────

# What a check asks, word for word as the page says it before the button is pressed.
_ASKS = {"weather": "The weather in Toronto today", "web_search": "Height of the CN Tower", "calculator": "18% of 240"}


async def _call(app, tool_id: str) -> ToolOutcome | None:
    ctx = CallContext(session_id=None, turn_id=None)
    if tool_id == "weather":
        return await executor.run(app, builtin.WEATHER, {"place": "Toronto", "period": "today"}, ctx)
    if tool_id == "web_search":
        return await runtime.call(app, builtin.WEB_SEARCH, {"query": _ASKS[tool_id]}, ctx, web_search.execute)
    if tool_id == "calculator":
        return await runtime.call(app, builtin.CALC, {"expression": _ASKS[tool_id]}, ctx, calc.execute)
    return None


def _sample(tool_id: str, out: ToolOutcome) -> str:
    if tool_id == "web_search":
        return out.result["text"].splitlines()[0].partition(". ")[2][:160] if out.result["result_count"] else "Nothing was found."
    return out.line


async def check(app, tool_id: str) -> dict[str, Any] | None:
    """{ok, reasonCode, sample, durationMs}. A tool with nothing harmless to ask is asked for its state."""
    began = time.monotonic()
    if (own := await _added(app, tool_id)) is not None:
        why = await AddedConnectors.for_app(app).check(own.id)
        return {"ok": why is None, "reasonCode": why, "sample": None, "durationMs": int((time.monotonic() - began) * 1000)}
    out = await _call(app, tool_id)
    if out is None:
        row = next((t for t in await listing.tools(app) if t["id"] == tool_id), None)
        if row is None:
            return None
        ok, why, sample = row["state"] == listing.READY, row["reasonCode"], None
    else:
        ok, why = out.executed, out.error_code
        sample = _sample(tool_id, out) if ok else out.line
    return {"ok": ok, "reasonCode": why, "sample": sample, "durationMs": int((time.monotonic() - began) * 1000)}
