"""Tools served by a tool server, run through the one tool runtime (VOX-TLS-013, VOX-TLS-022).

    run(app, name, args, ctx)   the call a run makes: the network decision, the confirmation, the
                                strict arguments, the time limit, the audit row and the receipt are
                                the runtime's (app/local/tools/runtime.py); this adds an executor
    serves(name)                whether a tool server serves this tool
    offered(app)                the tools this session may use, without those of a connector that is
                                off or degraded, or that changed since they were approved
    health(app)                 [{name, state, reason}] for the dashboard; tries a server that has not
                                been tried, for a moment
    snapshot(app)               the same from what is already known, for the health route

A result with `untrusted_result` in its record is returned bounded and NOT wrapped: whoever puts it
before a model wraps it, once, at that boundary.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from contextlib import nullcontext
from typing import Any

from app.local import tenancy
from app.local.connectors.approval import Approvals
from app.local.connectors.catalog import CONNECTORS, Connector, ConnectorTool
from app.local.connectors.services import Services, secret_reader
from app.local.connectors.supervisor import (
    DEGRADED,
    NOT_STARTED,
    OFF,
    OK,
    ConnectorError,
    Supervisor,
)
from app.local.egress import gate
from app.local.observability import trace as traces
from app.local.tools import runtime
from app.local.tools.network import network_decision, product_mode
from app.local.tools.registry import REASON_MODE_NOT_ALLOWED, canonical_mode, tool_registry
from app.local.tools.runtime import CallContext, ToolFailed, ToolOutcome, ToolRefused, ToolResult
from app.local.tools.spec import ToolSpec

TOOL_ERROR, BAD_ANSWER = "tool_error", "bad_answer"
UNREACHABLE = "unreachable"
FIRST_CHECK_S = 2.0

_SERVED: dict[str, tuple[Connector, ConnectorTool]] = {
    t.name: (c, t) for c in CONNECTORS for t in c.tools}


_KIND, _BEHIND = {"weather": gate.WEATHER}, {"weather": "the weather service"}


def services(app) -> Services:
    """The services on this machine that the engine may visit, made on first use. It connects to none."""
    found = getattr(app.state, "connector_services", None)
    if found is None:
        address = getattr(getattr(app.state, "settings", None), "bookhound_url", "")
        found = app.state.connector_services = Services(
            [c for c in CONNECTORS if c.service], {"books": address}, secret_reader(app), Approvals.for_app(app))
    return found


def supervisor(app) -> Supervisor:
    """The engine's supervisor, made on first use from its configuration. It starts nothing."""
    found = getattr(app.state, "connectors", None)
    if found is None:
        settings = getattr(app.state, "settings", None)
        found = app.state.connectors = Supervisor(
            [c for c in CONNECTORS if not c.service], getattr(settings, "connector_env", None) or {})
    return found


async def close(app) -> None:
    """Engine shutdown: no tool server outlives it."""
    if getattr(app.state, "connectors", None) is not None:
        await app.state.connectors.close()


def serves(name: str) -> bool:
    return name in _SERVED


def connector_of(name: str) -> Connector | None:
    return _SERVED[name][0] if name in _SERVED else None


async def run(app, name: str, args: Any, ctx: CallContext) -> ToolOutcome:
    """Run a tool that a tool server serves. Raises KeyError for any other (see serves())."""
    connector, tool = _SERVED[name]
    spec = tool_registry(app).get(name)
    timeout_ms = tool.timeout_ms or spec.timeout_ms

    async def execute(checked: dict) -> ToolResult:
        servers = services(app) if connector.service else supervisor(app)
        tenant = tenancy.current_tenant()

        def failure(code: str, kind: type[ToolFailed] = ToolFailed) -> ToolFailed:
            return kind(code, connector.lines.get(code))

        began, how = traces.now_ms(), "ok"
        try:
            # A server of our own that asks the internet does it in another process, without the database: what it is told is written down here.
            out = gate.going_out(_KIND.get(connector.name, connector.name), to=_BEHIND.get(connector.name, connector.name),
                                 text=json.dumps(checked, ensure_ascii=False)) if spec.network == "remote" and not connector.service else nullcontext()
            async with out:
                failed, structured, text = await servers.call(connector.name, tool, checked, tenant, timeout_ms / 1000)
            how = "refused" if failed else "ok"
        except gate.NotRecorded as exc:
            how = exc.code
            raise failure(exc.code) from None
        except ConnectorError as exc:
            how = exc.code
            raise failure(exc.code, ToolRefused if exc.disabled else ToolFailed) from None
        except asyncio.CancelledError:
            how = "timed_out"
            raise
        finally:
            if (trace := traces.current()) is not None:
                trace.add("connector", name=connector.name, since_ms=began, status=how, connector=connector.name, tool=name)
        if failed:
            # The server's words are used for one thing: to find the code they stand for.
            said = text.lower()
            code = next((c for words, c in connector.errors.items() if words in said), TOOL_ERROR)
            if connector.service:
                servers.wait(connector.name, tenant, tool, code)
            elif code == UNREACHABLE:
                servers.degrade(connector.name, tenant, code)
            raise failure(code)
        if tool.shape is None:
            return ToolResult(fields=structured if isinstance(structured, Mapping) else {})
        try:
            whole, count = tool.shape(structured, spec.result["properties"]["text"]["maxLength"])
        except ValueError:
            raise failure(BAD_ANSWER) from None
        return ToolResult(fields={"text": whole, "result_count": count})

    return await runtime.call(app, name, args, ctx, execute, connector=connector.name,
                              timeout_ms=timeout_ms)


async def offered(app) -> tuple[ToolSpec, ...]:
    tenant, usable = tenancy.current_tenant(), []
    for spec in await runtime.offered(app):
        connector = connector_of(spec.name)
        if (connector is None
                or (await services(app).usable(connector.name, spec.name, tenant) if connector.service
                    else supervisor(app).usable(connector.name, spec.name, tenant))):
            usable.append(spec)
    return tuple(usable)


async def _refused(app, connector: Connector) -> str | None:
    """Why this session may not use the connector at all, before any process is thought of."""
    registry, mode = tool_registry(app), canonical_mode(product_mode(app))
    specs = [registry.get(t.name) for t in connector.tools]
    if not any(mode in s.modes for s in specs):
        return REASON_MODE_NOT_ALLOWED
    if all(s.network == "remote" for s in specs):
        decision = await network_decision(app)
        if not decision.allowed:
            return decision.reason
    return None


async def health(app) -> list[dict[str, str]]:
    """Each connector for the caller's tenant: ok, degraded or off, with a reason code. One that has
    not been tried, or whose wait after a failure is over, is tried now."""
    tenant = tenancy.current_tenant()

    async def now(c: Connector) -> tuple[str, str]:
        return (await services(app).state(c.name, tenant) if c.service
                else supervisor(app).state(c.name, tenant))

    off = {c.name: await _refused(app, c) for c in CONNECTORS}
    checks = []
    for c in CONNECTORS:
        if off[c.name] is not None:
            continue
        if c.service:
            if await services(app).stale(c.name, tenant):
                checks.append(services(app).check(c.name, tenant))
        elif await now(c) == (OFF, NOT_STARTED):
            checks.append(supervisor(app).check(c.name, tenant))
    if checks:
        running = [asyncio.create_task(check) for check in checks]
        supervisor(app).adopt(running)   # one that takes longer goes on; the next read has it
        await asyncio.wait(running, timeout=FIRST_CHECK_S)
    rows = []
    for c in CONNECTORS:
        state, reason = (OFF, off[c.name]) if off[c.name] else await now(c)
        rows.append({"name": c.name, "state": state, "reason": reason})
    return rows


async def held_back(app, connector: Connector) -> tuple[dict[str, str], dict[str, dict]]:
    """(the tools of a service that are not called, and why; what the changed ones say of themselves now)."""
    return await services(app).disabled(connector.name, tenancy.current_tenant()) if connector.service else ({}, {})


async def look_again(app, connector: Connector) -> None:
    """Read the tool list now, after the person changed what may be used."""
    if connector.service:
        await services(app).check(connector.name, tenancy.current_tenant())


def snapshot(app) -> list[dict[str, str]]:
    """Each connector on this engine from what is known, with no tenant, no database, no start and no
    request: the health route is public and polled. The worst state among the tenants'."""
    registry, mode = tool_registry(app), canonical_mode(product_mode(app))
    rows = []
    for c in CONNECTORS:
        known = (services(app) if c.service else supervisor(app)).states(c.name)
        if not any(mode in registry.get(t.name).modes for t in c.tools):
            state, reason = OFF, REASON_MODE_NOT_ALLOWED
        elif not c.service and (why := supervisor(app).off_reason(c.name)):
            state, reason = OFF, why
        else:
            state, reason = next((k for wanted in (DEGRADED, OK) for k in known if k[0] == wanted),
                                 (OFF, NOT_STARTED))
        rows.append({"name": c.name, "state": state, "reason": reason})
    return rows
