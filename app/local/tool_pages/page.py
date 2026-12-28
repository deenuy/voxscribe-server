"""What GET /v1/tools/{id} and its check answer, the same for every tool.

    about(app, id)    everything on the page. It looks, and changes nothing
    now(app, id)      the person's own entries at this moment
    act(app, id)      the engine's part of the next step: it opens a window, and never installs or allows anything
    check(app, id)    one real, harmless use of each part, through the tool runtime: the network decision, the time
                      limit and the audit row are those of any call

Health and a check are two things. Health is what can be told without using the tool: an app that runs, a permission
that was given. A check proves that an answer comes back.
"""
from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from app.local.tool_pages import added, apple, books, everyday, online, things
from app.local.tool_pages.contracts import Now, Profile, Verified
from app.local.tool_pages.machine import machine
from app.local.tools import builtin, listing

DAYS = 7
PROFILES: Mapping[str, Profile] = {p.id: p for m in (everyday, online, books, apple, things) for p in m.PROFILES}
_STEPS = ("understand", "ask", "do", "check", "write", "say")


async def _find(app, tool_id: str) -> tuple[dict[str, Any], Profile, str | None] | None:
    """(its entry in the list, its profile, the id of an added connector)."""
    row = next((t for t in await listing.tools(app) if t["id"] == tool_id), None)
    if row is None:
        return None
    if (own := await added.profile(app, tool_id)) is not None:
        return row, own[0], own[1].id
    return row, PROFILES[tool_id], None


async def about(app, tool_id: str) -> dict[str, Any] | None:
    found = await _find(app, tool_id)
    if found is None:
        return None
    row, tool, own = found
    health, connection = await tool.health(app, row), tool.connection(app)
    usable = row["state"] == listing.READY
    names = [a["name"] for a in row["actions"]]
    return {
        **row, "connection": connection, "settings": await tool.settings(app),
        "steps": [{"name": n, "next": list(after)} for n, after in sorted(tool.steps().items(), key=lambda e: _order(e[0]))],
        "lately": await _lately(app, [builtin.ADDED_CALL] if own else names, connector=own), "checkAsks": tool.asks,
        "guide": {
            "runsOn": connection.provider if row["network"] == "remote" and connection.provider else await machine(),
            "parts": health.parts, "setup": health.next, "limits": tool.limits,
            "can": [{"name": n, "title": tool.can.get(n), "available": usable and n not in health.blocked, "reasonCode": health.blocked.get(n)}
                    for n in names],
            "examples": [{"text": e.text, "effect": e.effect, "available": usable and e.uses not in health.blocked} for e in tool.examples]}}


def _order(step: str) -> int:
    return _STEPS.index(step) if step in _STEPS else len(_STEPS)


async def _lately(app, names: list[str], *, connector: str | None = None) -> dict[str, Any]:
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


async def check(app, tool_id: str) -> dict[str, Any] | None:
    """`ok` when every part that the person allowed answered. One they did not allow is told, and spoils nothing."""
    began = time.monotonic()
    found = await _find(app, tool_id)
    if found is None:
        return None
    row, tool, _own = found
    if tool.verify is None:
        ready = row["state"] == listing.READY
        parts = [Verified(row["name"], ready, row["reasonCode"], None, 0)]
    else:
        parts = await tool.verify(app)
    wrong = [p for p in parts if not p.ok]
    failed = [p for p in wrong if p.reasonCode != _NOT_ALLOWED] or (wrong if len(wrong) == len(parts) else [])
    return {"ok": not failed, "reasonCode": failed[0].reasonCode if failed else None, "parts": parts,
            "sample": next((p.sample for p in failed or parts if p.sample), None), "durationMs": int((time.monotonic() - began) * 1000)}


_NOT_ALLOWED = "not_permitted"


async def now(app, tool_id: str) -> list[Now] | None:
    """What is there at this moment, read for the person who opened the page. Nothing is made up: a list that is empty
    is told as empty, and one that could not be read as that. A tool that may not be used now is not asked."""
    found = await _find(app, tool_id)
    if found is None:
        return None
    row, tool, _own = found
    return await tool.now(app) if tool.now is not None and row["state"] == listing.READY else []


async def act(app, tool_id: str) -> bool | None:
    """Do the engine's part of the next step the page shows. False when there is none, or it did not work."""
    found = await _find(app, tool_id)
    if found is None:
        return None
    row, tool, _own = found
    if tool.act is None or (step := (await tool.health(app, row)).next) is None or step.action is None:
        return False
    try:
        return await tool.act(app)
    except (OSError, TimeoutError):
        return False
