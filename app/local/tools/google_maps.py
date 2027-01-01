"""Google Maps as a tool: its records, its key, the limits, and one call of a tool of Google's over MCP (docs/tools/google_maps.md).

Code calls it (app/local/places/: maps.py for places, where.py for a way, weather.py); no model sees its definition or writes its words. The key is the one saved under Tools, else
VOXSCRIBE_GOOGLE_MAPS_KEY. It goes in one header, and never to a log. A key that was refused is not tried again for five minutes, unless
it is replaced.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime

from app.local import tenancy
from app.local.egress import gate

log = logging.getLogger("app.local.tools.google_maps")

MAPS_SEARCH = "maps.search_places"
MAPS_ROUTE = "maps.way"
MAPS_WEATHER = "maps.weather"
MAPS_SENDS = "What you look for, the time you want, and your town or a saved address, to Google"
CONNECTOR = "google_maps"
ADDRESS = "https://mapstools.googleapis.com/mcp"
TOOL = "search_places"
KEY_HEADER = "x-goog-api-key"
A_DAY = 100                     # searches and forecasts in a day, for everybody on this engine
WAYS = "compute_routes"
WAYS_A_MONTH = 5_000            # with traffic a way is of the dearer kind; so many are free in a month
FARTHEST_M = 50_000
WAIT_S = 300.0
A_CHECK = "public library in Toronto"       # what is asked to see whether a key works: nothing of the person's
NO_KEY, REFUSED, OVER, CHECKING = "no_secret", "credential_refused", "allowance_used", "not_started"

MAPS_RECORD = {
    "name": MAPS_SEARCH,
    "summary": "Find places near the person on Google Maps.",
    "args": {"type": "object", "additionalProperties": False, "required": ["query", "within_m"], "properties": {
        "query": {"type": "string", "maxLength": 300, "description": "what is looked for, and when"},
        "within_m": {"type": "integer", "minimum": 100, "maximum": FARTHEST_M}}},
    "result": {"type": "object", "additionalProperties": False, "required": ["result_count"], "properties": {
        "result_count": {"type": "integer", "minimum": 0, "maximum": 100}}},
    "side_effect": "read",
    "confirm": "none",
    "modes": ["personal"],
    "network": "remote",
    "lane": "delegate",
    "timeout_ms": 10_000,
    "templates": {
        "success": "I found places on Google Maps.",
        "failure": "I can't reach Google Maps right now.",
        "timeout": "Google Maps took too long to answer.",
        "refused": "I can't ask Google Maps here.",
        "invalid": "I need to know what to look for.",
    },
    "audit": {"store": ["within_m"], "hash": ["query"]},
    "untrusted_result": True,
    "private_result": False,
    "sends_composed_text": True,
}


MAPS_RECORDS = (
    MAPS_RECORD,
    MAPS_RECORD | {
        "name": MAPS_ROUTE,
        "summary": "Find how long a way takes, with the traffic.",
        "args": {"type": "object", "additionalProperties": False, "required": ["mode"], "properties": {
            "mode": {"type": "string", "maxLength": 12, "enum": ["DRIVE", "WALK", "BICYCLE", "TRANSIT"]}}},
        "templates": MAPS_RECORD["templates"] | {"success": "I looked up the way on Google Maps.", "invalid": "I need to know where to."},
        "audit": {"store": ["mode"], "hash": []},
    },
    MAPS_RECORD | {
        "name": MAPS_WEATHER,
        "summary": "The weather now, today or tomorrow, at home or in a town.",
        "args": {"type": "object", "additionalProperties": False, "required": ["period"], "properties": {
            "period": {"type": "string", "maxLength": 8, "enum": ["today", "tomorrow"]}}},
        "result": {"type": "object", "additionalProperties": False, "required": ["summary", "source", "result_count"], "properties": {
            "summary": {"type": "string", "maxLength": 1_000}, "source": {"type": "string", "maxLength": 100}, "forecast": {"type": "string", "maxLength": 2_000},
            "result_count": {"type": "integer", "minimum": 0, "maximum": 100}}},
        "templates": MAPS_RECORD["templates"] | {"success": "{summary}", "invalid": "I need a town for the weather."},
        "audit": {"store": ["period"], "hash": []},
    },
)


class MapsFailed(Exception):
    """`code` is fixed text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def key(app) -> str:
    """The key, or nothing. One that cannot be read counts as none."""
    from app.local import connector_secrets  # lazy: no import cycle

    try:
        with tenancy.system_scope() if tenancy.current() == tenancy.TRIAL else contextlib.nullcontext():       # a trial has no key of its own
            saved = await connector_secrets.read_secret(app, CONNECTOR)
    except Exception as exc:  # noqa: BLE001 - the setting may still have one
        log.warning("maps: the saved key was not read error=%s", type(exc).__name__)
        saved = None
    return (saved.secret if saved is not None else "") or getattr(getattr(app.state, "settings", None), "google_maps_key", "") or ""


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def _refused(app, value: str) -> bool:
    which, at = getattr(app.state, "maps_refused", None) or ("", 0.0)
    return which == _digest(value) and time.monotonic() - at < WAIT_S


async def _count(app, sql: str, params: tuple):
    """The count belongs to the engine and not to a person."""
    with tenancy.system_scope():
        async with app.state.store.pool.connection() as conn:
            row = await (await conn.execute(sql, params)).fetchone()
            await conn.commit()
            return row


async def state(app) -> str | None:
    """Why it cannot be used now, or None. No request."""
    value = await key(app)
    if not value:
        return NO_KEY
    if _refused(app, value):
        return REFUSED
    try:
        return OVER if await used_today(app) >= A_DAY else None
    except Exception as exc:  # noqa: BLE001 - the list of tools is shown without the count
        log.warning("maps: the count was not read error=%s", type(exc).__name__)
        return None


def worked(app, value: str) -> None:
    app.state.maps_worked = _digest(value)


async def _check(app) -> None:
    from app.local.tools import runtime  # lazy: no import cycle

    async def look(args: dict) -> runtime.ToolResult:
        try:
            found = await ask(app, {"text_query": args["query"], "page_size": 1})
        except MapsFailed as exc:
            raise runtime.ToolFailed(exc.code) from None
        return runtime.ToolResult(fields={"result_count": len(found.get("places") or []) if isinstance(found, Mapping) else 0})
    await runtime.call(app, MAPS_SEARCH, {"query": A_CHECK, "within_m": 5_000}, runtime.CallContext(session_id=None, turn_id=None), look)


async def shown(app) -> str | None:
    """The same for the list of tools, where a key counts only after Google answered with it. One real search is made beside the list,
    once for each key and start of the engine; until it is back the list says that it is being looked at."""
    if (why := await state(app)) is not None:
        return why
    digest = _digest(await key(app))
    if getattr(app.state, "maps_worked", "") == digest:
        return None
    under_way = getattr(app.state, "maps_checking", None)
    if under_way is None or under_way[0] != digest:
        app.state.maps_checking = under_way = (digest, asyncio.get_running_loop().create_task(_check(app), name="maps-check"))
    return CHECKING if not under_way[1].done() else "unreachable"


async def used_today(app) -> int:
    row = await _count(app, "SELECT calls FROM map_calls WHERE day = %s", (datetime.now(UTC).date(),))
    return row[0] if row else 0


async def tell(app, again_days: int) -> bool:
    """Whether it has to be said aloud now that answers can come from Google Maps: the first time, and then after `again_days`."""
    return await _count(app, "UPDATE map_calls SET told = true WHERE day = %s AND NOT EXISTS (SELECT 1 FROM map_calls WHERE told AND day > current_date - %s::int) RETURNING calls",
                        (datetime.now(UTC).date(), again_days)) is not None


async def ways_this_month(app) -> int:
    ((n,),) = [await _count(app, "SELECT coalesce(sum(ways), 0)::int FROM map_calls WHERE day >= %s", (datetime.now(UTC).date().replace(day=1),))]
    return n


async def _counted(app, tool: str) -> bool:
    """Whether it may be asked once more. Counted before it is made, so that a call that fails counts too."""
    today = datetime.now(UTC).date()
    if tool == WAYS:
        return await _count(app, "INSERT INTO map_calls AS m (day, ways) SELECT %s, 1 WHERE (SELECT coalesce(sum(ways), 0) FROM map_calls WHERE day >= %s) < %s"
                                 " ON CONFLICT (day) DO UPDATE SET ways = m.ways + 1 RETURNING ways", (today, today.replace(day=1), WAYS_A_MONTH)) is not None
    return await _count(app, "INSERT INTO map_calls AS m (day, calls) VALUES (%s, 1) ON CONFLICT (day) DO UPDATE SET calls = m.calls + 1 WHERE m.calls < %s RETURNING calls",
                        (today, A_DAY)) is not None


async def ask(app, arguments: Mapping[str, object], tool: str = TOOL) -> object:
    """One call, counted before it is made. Raises MapsFailed; what Google says about a refusal is not read or logged."""
    from app.local.connectors.client import open_hosted  # lazy: no import cycle

    value = await key(app)
    if not value or _refused(app, value):
        raise MapsFailed(REFUSED if value else NO_KEY)
    if not await _counted(app, tool):
        raise MapsFailed(OVER)
    try:
        async with open_hosted(ADDRESS, value, header=KEY_HEADER, kind=gate.MAPS) as session:
            failed, found, text = await session.call(tool, arguments)
    except Exception as exc:
        problem = getattr(getattr(exc, "process", None), "problem", None)
        if problem in ("refused", REFUSED):
            app.state.maps_refused = (_digest(value), time.monotonic())
            raise MapsFailed(REFUSED) from None
        raise MapsFailed(problem or "unreachable") from None
    if failed:
        raise MapsFailed("tool_error")
    worked(app, value)
    if isinstance(found, Mapping):
        return found
    try:
        return json.loads(text)
    except ValueError:
        raise MapsFailed("bad_answer") from None
