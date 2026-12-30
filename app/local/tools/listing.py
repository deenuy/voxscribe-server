"""The tools as a person sees them, for GET /v1/tools: one entry per tool, with its actions.

Everything is derived: the name, summary, group and what it sends from builtin.TOOLS, the actions from the
registry's records, the server from the connector catalog, and the state from the same checks a
call goes through. Adding a tool to those two places is what adds it here.

  ready          it can be used now, or a part of it: then there is a reason for the rest
  off            the person's privacy setting keeps it off; they can change that
  needs_setup    it needs a secret or a permission that has not been given, or the secret given is
                 not accepted
  degraded       it is set up, and what it depends on does not answer
  not_available  not in this product, or not on this engine

`reasonCode` says why a tool is not ready: a code, never text from a server.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.local.connectors import executor
from app.local.connectors.added import TOOL_CHANGED, TOOL_MISSING, AddedConnectors
from app.local.connectors.services import KEY_LOST, NO_SECRET, REFUSED
from app.local.connectors.supervisor import DEGRADED, NOT_STARTED, OK
from app.local.devices import link
from app.local.tools import apple, google_maps, things, web_search
from app.local.tools.builtin import TOOLS, tool_key
from app.local.tools.network import REASON_PRIVACY, network_decision, product_mode
from app.local.tools.registry import tool_registry
from app.local.tools.spec import NETWORKS

READY, OFF, NEEDS_SETUP, NOT_AVAILABLE = "ready", "off", "needs_setup", "not_available"
UNREACHABLE = "unreachable"

# What an engine tool depends on outside the engine, asked only when the tool may run.
_REACHABLE: dict[str, Callable[[], Awaitable[bool]]] = {"web": lambda: web_search.is_reachable()}


async def tools(app) -> list[dict[str, Any]]:
    """Every tool, in the registry's order, with its state for the caller's tenant."""
    registry, mode = tool_registry(app), product_mode(app)
    decision = await network_decision(app)
    connectors = {row["name"]: row for row in await executor.health(app)}
    grouped: dict[str, list] = {}
    for spec in registry.specs():
        grouped.setdefault(tool_key(spec.name), []).append(spec)
    rows = []
    for key, specs in grouped.items():
        if key == "added":              # each one that was added has its own row, below
            continue
        known, server = TOOLS[key], executor.connector_of(specs[0].name)
        # A fast tool runs in the engine for a voice turn, even when a run reaches it through a server.
        builtin = server is None or all(s.lane == "fast" for s in specs)
        refusals = [registry.permits(s, mode, decision) for s in specs]
        if all(refusals):
            why = refusals[0]
            state = OFF if why == REASON_PRIVACY else NOT_AVAILABLE
        elif not builtin:
            state, why = _served(connectors[server.name])
            if why in (TOOL_CHANGED, TOOL_MISSING) and len((await executor.held_back(app, server))[0]) < len(server.tools):
                state = READY                   # the others work: the reason says that a part waits
        elif key == "apple":
            state, why = await _apple(app)
        elif key == "things":
            state, why = _things(app)
        elif key == "maps":
            state, why = await _maps(app)
        elif key in _REACHABLE and not await _REACHABLE[key]():
            state, why = DEGRADED, UNREACHABLE
        else:
            state, why = READY, None
        rows.append({
            "id": known.id, "name": known.name, "summary": known.summary, "group": known.group,
            "kind": "mcp" if not builtin or key == "web" else "builtin",
            "network": max((s.network for s in specs), key=NETWORKS.index),
            "sends": known.sends, "state": state, "reasonCode": why,
            "needsSecret": key == "maps" or server is not None and server.needs_secret,
            "connectorId": google_maps.CONNECTOR if key == "maps" else server.name if server is not None else None,
            "actions": [{"name": s.name, "summary": s.summary, "sideEffect": s.side_effect,
                         "confirm": s.confirm} for s in specs]})
    return [*rows, *await _added(app, mode, decision)]


async def _added(app, mode: str, decision) -> list[dict[str, Any]]:
    if mode != "personal":
        return []
    rows = []
    for c in await AddedConnectors.for_app(app).all():
        offline = not decision.allowed and not c.local
        state = OFF if offline else NEEDS_SETUP if c.reason in ("credential_refused", "key_lost") else DEGRADED if c.reason else READY
        rows.append({
            "id": f"added-{c.id}", "name": c.title, "summary": f"{len(c.tools)} tools at {c.host}.", "group": "added", "kind": "mcp",
            "network": "local" if c.local else "remote", "sends": f"What you ask of it, to {c.host}", "state": state,
            "reasonCode": decision.reason if offline else c.reason, "needsSecret": False, "connectorId": None,
            "actions": [{"name": t.name, "summary": t.summary or t.name, "sideEffect": "read" if t.reads_only else "write",
                         "confirm": "none"} for t in c.tools]})
    return rows


def _served(row: dict[str, str]) -> tuple[str, str | None]:
    """A connector's health as a tool's state."""
    if row["state"] == OK:
        return READY, None
    if row["reason"] in (NO_SECRET, KEY_LOST, REFUSED):
        return NEEDS_SETUP, row["reason"]
    if row["state"] == DEGRADED or row["reason"] == NOT_STARTED:      # still answering its first check
        return DEGRADED, row["reason"]
    return NOT_AVAILABLE, row["reason"]


async def _maps(app) -> tuple[str, str | None]:
    why = await google_maps.shown(app)
    return (READY if why is None else NEEDS_SETUP if why in (google_maps.NO_KEY, google_maps.REFUSED) else DEGRADED), why


def _things(app) -> tuple[str, str | None]:
    why = things.problem(app)
    if why is None:
        return READY, None
    return (DEGRADED if why == link.AWAY else NEEDS_SETUP), why


async def _apple(app) -> tuple[str, str | None]:
    """Ready when the helper is allowed calendars or reminders: a person may want only one."""
    why = await apple.problem(app, "calendar")
    if why == apple.NOT_PERMITTED:
        why = await apple.problem(app, "reminders")
    if why is None:
        return READY, None
    if why in (apple.ABSENT, apple.NOT_PERMITTED):
        return NEEDS_SETUP, why
    return NOT_AVAILABLE if why == apple.NOT_THIS_PERSON else DEGRADED, why
