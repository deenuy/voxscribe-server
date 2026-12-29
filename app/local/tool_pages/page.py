"""What GET /v1/tools/{id} and its check answer, the same for every tool.

    about(app, id)    everything on the page. It looks, and changes nothing
    now(app, id)      the person's own entries at this moment
    act(app, id)      the engine's part of the next step: it opens a window, and never installs or allows anything
    look(app, id, ..) one call of a reading tool with its answer as data, for somebody who wants to see it
    check(app, id)    one real, harmless use of each part, through the tool runtime: the network decision, the time
                      limit and the audit row are those of any call

Health and a check are two things. Health is what can be told without using the tool: an app that runs, a permission
that was given. A check proves that an answer comes back.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import Any

from app.local.connectors import approval, executor
from app.local.connectors.catalog import definition_digest
from app.local.machine import machine
from app.local.tool_pages import added, apple, books, everyday, online, things, watching
from app.local.tool_pages.contracts import Now, Profile, Verified
from app.local.tools import builtin, listing
from app.local.tools.runtime import CallContext, tool_registry

DAYS = 7
PROFILES: Mapping[str, Profile] = {p.id: p for m in (everyday, online, books, apple, things, watching) for p in m.PROFILES}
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
            "runsOn": connection.provider if row["network"] == "remote" and connection.provider and connection.startedBy != "somebody_else" else await machine(),
            "parts": health.parts, "setup": health.next, "limits": tool.limits,
            "can": [{"name": n, "title": tool.can.get(n), "available": usable and n not in health.blocked, "reasonCode": health.blocked.get(n)}
                    for n in names],
            "placeholder": tool.placeholder or f"Ask {row['name']}...",
            "examples": [{"text": e.text, "effect": e.effect, "icon": e.icon, "available": usable and e.uses not in health.blocked} for e in tool.examples]}}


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


async def look(app, tool_id: str, action: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """One call of a connector's reading tool, with its answer as data: what a model would be given, and nothing written by one.
    It goes through the tool runtime like any call. None: there is no such tool, or it is not one that only reads."""
    found = await _find(app, tool_id)
    spec = tool_registry(app).get(action)
    if found is None or action not in found[1].can or executor.connector_of(action) is None or spec is None or spec.side_effect != "read":
        return None
    began = time.monotonic()
    outcome = await executor.run(app, action, args, CallContext(session_id=None, turn_id=None))
    text = outcome.result.get("text") if outcome.executed else None
    try:
        answer = json.loads(text) if text is not None else outcome.result if outcome.executed else None
    except ValueError:
        answer = {"text": text}
    return {"action": action, "arguments": args, "status": outcome.status, "reasonCode": outcome.error_code,
            "answer": answer, "durationMs": int((time.monotonic() - began) * 1000)}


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


# ── a tool that its server changed ───────────────────────────────────────────


async def changes(app, tool_id: str) -> list[dict[str, Any]] | None:
    """Each changed tool: what it said when it was approved, what it says now, and the digest that an approval names."""
    found = await _find(app, tool_id)
    if found is None:
        return None
    connector = executor.connector_of(next(iter(found[1].can), ""))
    if connector is None:
        return []
    _held, changed = await executor.held_back(app, connector)
    remote, store = {t.name: t.remote for t in connector.tools}, approval.Approvals.for_app(app)
    rows = []
    for name, now_ in changed.items():
        before = await store.last(connector.name, remote[name])
        rows.append({"tool": name, "title": found[1].can.get(name), "remote": remote[name], "digest": definition_digest(now_),
                     "onlyReads": approval.only_reads(now_), "beforeKept": before is not None,
                     "changes": approval.changes(before or {}, now_)})
    return rows


async def approve(app, tool_id: str, name: str, digest: str) -> None:
    """The person's yes to one version of one tool. Raises NotApproved when it is not the version they were shown."""
    connector = executor.connector_of(name)
    _held, changed = await executor.held_back(app, connector) if connector is not None and name in PROFILES[tool_id].can else ({}, {})
    tool = next((t for t in connector.tools if t.name == name), None) if name in changed else None
    if tool is None:
        raise approval.NotApproved("nothing_to_approve")
    await approval.Approvals.for_app(app).approve(connector.name, tool, changed[name], digest)
    await executor.look_again(app, connector)
