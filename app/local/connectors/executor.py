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
from typing import Any

from app.local import tenancy
from app.local.connectors.catalog import CONNECTORS, Connector, ConnectorTool
from app.local.connectors.supervisor import (
    DEGRADED,
    NOT_STARTED,
    OFF,
    OK,
    ConnectorError,
    Supervisor,
)
from app.local.tools import runtime
from app.local.tools.network import network_decision, product_mode
from app.local.tools.registry import REASON_MODE_NOT_ALLOWED, canonical_mode, tool_registry
from app.local.tools.runtime import CallContext, ToolFailed, ToolOutcome, ToolRefused, ToolResult
from app.local.tools.spec import ToolSpec

TOOL_ERROR = "tool_error"
UNREACHABLE = "unreachable"
FIRST_CHECK_S = 2.0

_SERVED: dict[str, tuple[Connector, ConnectorTool]] = {
    t.name: (c, t) for c in CONNECTORS for t in c.tools}


def supervisor(app) -> Supervisor:
    """The engine's supervisor, made on first use from its configuration. It starts nothing."""
    found = getattr(app.state, "connectors", None)
    if found is None:
        settings = getattr(app.state, "settings", None)
        found = app.state.connectors = Supervisor(
            CONNECTORS, getattr(settings, "connector_env", None) or {})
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
        servers, tenant = supervisor(app), tenancy.current_tenant()
        try:
            failed, structured, text = await servers.call(connector.name, tool, checked, tenant,
                                                          timeout_ms / 1000)
        except ConnectorError as exc:
            raise (ToolRefused if exc.disabled else ToolFailed)(exc.code) from None
        if failed:
            # The server's words are used for one thing: to find the code they stand for.
            code = next((c for words, c in connector.errors.items() if text.endswith(words)),
                        TOOL_ERROR)
            if code == UNREACHABLE:
                servers.degrade(connector.name, tenant, code)
            raise ToolFailed(code)
        if not tool.as_text:
            return ToolResult(fields=structured if isinstance(structured, Mapping) else {})
        limit = spec.result["properties"]["text"]["maxLength"]
        whole = (json.dumps(structured, ensure_ascii=False, separators=(",", ":"))
                 if structured is not None else text)
        return ToolResult(fields={"text": whole[:limit], "result_count": _count(structured)})

    return await runtime.call(app, name, args, ctx, execute, connector=connector.name,
                              timeout_ms=timeout_ms)


def _count(structured: Any) -> int:
    """How many items came back: the length of the first list in the answer, or one."""
    if isinstance(structured, Mapping):
        return next((min(len(v), 10_000) for v in structured.values() if isinstance(v, list)), 1)
    return 1 if structured else 0


async def offered(app) -> tuple[ToolSpec, ...]:
    servers, tenant = supervisor(app), tenancy.current_tenant()
    return tuple(s for s in await runtime.offered(app)
                 if s.name not in _SERVED
                 or servers.usable(_SERVED[s.name][0].name, s.name, tenant))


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
    """Each connector for the caller's tenant: ok, degraded or off, with a reason code."""
    servers, tenant = supervisor(app), tenancy.current_tenant()
    off = {c.name: await _refused(app, c) for c in CONNECTORS}
    untried = [n for n, why in off.items()
               if why is None and servers.state(n, tenant) == (OFF, NOT_STARTED)]
    if untried:
        checks = [asyncio.create_task(servers.check(n, tenant)) for n in untried]
        servers.adopt(checks)            # one that takes longer goes on; the next read has it
        await asyncio.wait(checks, timeout=FIRST_CHECK_S)
    rows = []
    for name, why in off.items():
        state, reason = (OFF, why) if why else servers.state(name, tenant)
        rows.append({"name": name, "state": state, "reason": reason})
    return rows


def snapshot(app) -> list[dict[str, str]]:
    """Each connector on this engine from what is known, with no tenant, no database and no start:
    the health route is public and polled. The worst state among the tenants' processes."""
    servers = supervisor(app)
    registry, mode = tool_registry(app), canonical_mode(product_mode(app))
    rows = []
    for c in CONNECTORS:
        known = servers.states(c.name)
        if not any(mode in registry.get(t.name).modes for t in c.tools):
            state, reason = OFF, REASON_MODE_NOT_ALLOWED
        elif why := servers.off_reason(c.name):
            state, reason = OFF, why
        else:
            state, reason = next((k for wanted in (DEGRADED, OK) for k in known if k[0] == wanted),
                                 (OFF, NOT_STARTED))
        rows.append({"name": c.name, "state": state, "reason": reason})
    return rows
