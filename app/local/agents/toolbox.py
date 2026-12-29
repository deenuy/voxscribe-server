"""The tools of a run: what executes each, which a role may be shown, and what the role reads back.

A role never calls anything here. The engine does, after checking what the role asked for, and always
through the tool runtime (app/local/tools/runtime.py): the network decision, the approval, the strict
arguments, the time limit, the audit row and the receipt are the runtime's.

To give runs a tool that a tool server serves, nothing is needed here (connectors/executor.py serves
it). For one the engine runs itself, add its executor to EXECUTORS. One that changes something also
needs its entry in changes.py, or no run is offered it.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from app.local.agents import changes
from app.local.agents.roles import Role
from app.local.connectors import executor as connectors
from app.local.tools import builtin, runtime, web_search
from app.local.tools.network import product_mode
from app.local.tools.registry import canonical_mode, tool_registry
from app.local.tools.runtime import CallContext, ToolFailed, ToolOutcome, ToolResult
from app.local.tools.spec import ToolSpec

# (app, the checked arguments, the call's context) -> the result
Executor = Callable[[Any, dict, CallContext], Awaitable[ToolResult]]


async def _web_search(app, args: dict, ctx: CallContext) -> ToolResult:
    return await web_search.execute(args)


def _reminders(app):
    from app.local.voice.reminder_store import ReminderStore

    return ReminderStore.for_voice(app)


def _now(app) -> datetime:
    clock = getattr(app.state, "clock", None)
    return clock() if clock else datetime.now(UTC)


def _reminders_changed(app) -> None:
    scheduler = getattr(app.state, "due_scheduler", None)
    if scheduler is not None:
        scheduler.notify()


async def _reminder_list(app, args: dict, ctx: CallContext) -> ToolResult:
    items = await _reminders(app).list_scheduled("reminder")
    return ToolResult(fields={"count": len(items)}, items=tuple(
        {"reminder_id": i.id, "when": i.fire_at.astimezone(i.tz).strftime("%A %-d %B %Y, %H:%M"), "text": i.text}
        for i in items))


async def _reminder_create(app, args: dict, ctx: CallContext) -> ToolResult:
    fire_at, now = datetime.fromisoformat(args["fire_at"]), _now(app)
    if fire_at <= now:
        raise ToolFailed("passed")
    row = await _reminders(app).add(kind="reminder", text=args["text"], fire_at=fire_at,
                                    time_zone=args["time_zone"], created_at=now,
                                    session_id=ctx.session_id, turn_id=ctx.turn_id)
    _reminders_changed(app)
    return ToolResult(fields={"reminder_id": row.id}, ref=row.id)


async def _reminder_cancel(app, args: dict, ctx: CallContext) -> ToolResult:
    row = await _reminders(app).cancel(args["reminder_id"], at=_now(app))
    if row is None:
        raise ToolFailed("not_scheduled")
    _reminders_changed(app)
    return ToolResult(fields={"reminder_id": row.id}, ref=row.id)


EXECUTORS: dict[str, Executor] = {
    builtin.WEB_SEARCH: _web_search,
    builtin.REMINDER_LIST: _reminder_list,
    builtin.REMINDER_CREATE: _reminder_create,
    builtin.REMINDER_CANCEL: _reminder_cancel,
}


def _executor(app, name: str) -> Executor | None:
    return (getattr(app.state, "run_executors", None) or {}).get(name) or EXECUTORS.get(name)


def role_tools(app, role: Role) -> list[ToolSpec]:
    """Every tool this role may ever choose from in this product: what an evaluation is recorded
    for. It does not change while a connector is down or a tool is withdrawn."""
    mode = canonical_mode(product_mode(app))
    return [spec for spec in tool_registry(app).specs() if role.may_use(spec.name) and mode in spec.modes
            and (connectors.serves(spec.name) or _executor(app, spec.name))
            and (spec.side_effect == "read" or changes.change_of(app, spec.name))]


async def offered(app, role: Role, blocked: Iterable[tuple[str, str]]) -> list[ToolSpec]:
    """Those of them that may run now: the network decision and the connector allow it, and the
    owner has not withdrawn it from this role."""
    blocked, now = set(blocked), {spec.name for spec in await connectors.offered(app)}
    return [s for s in role_tools(app, role) if s.name in now and (role.name, s.name) not in blocked]


async def call(app, name: str, args: Any, ctx: CallContext) -> ToolOutcome:
    if connectors.serves(name):
        return await connectors.run(app, name, args, ctx)
    execute = _executor(app, name)

    async def run(checked: dict) -> ToolResult:
        if execute is None:
            raise runtime.ToolRefused("no_executor")
        return await execute(app, checked, ctx)

    return await runtime.call(app, name, args, ctx, run)


def as_read(outcome: ToolOutcome) -> str:
    """What the role that asked is given of an executed call."""
    result = outcome.result or {}
    if isinstance(result.get("text"), str):
        return result["text"]
    if outcome.items:
        return json.dumps(list(outcome.items), ensure_ascii=False)
    return json.dumps({k: v for k, v in result.items() if k != "forecast"}, ensure_ascii=False)      # that is for a screen
