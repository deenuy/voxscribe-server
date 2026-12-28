"""GET /v1/tools: what the assistant can use, each tool with its state and its actions.

The list is app/local/tools/listing.py, and after it the trace viewer, which no conversation uses but which a
developer sets up in the same place. It holds no argument, result or secret.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.local import tenancy
from app.local.observability import sending
from app.local.tools import listing

router = APIRouter(prefix="/v1", tags=["tools"])


class ToolAction(BaseModel):
    name: str
    summary: str
    sideEffect: Literal["read", "write", "irreversible"]
    confirm: Literal["none", "announce", "ask", "ask_strict"]


class ToolItem(BaseModel):
    id: str
    name: str
    summary: str
    group: Literal["everyday", "knowledge", "calendar", "mail", "places", "web", "developer"]
    kind: Literal["builtin", "mcp"]
    network: Literal["none", "local", "remote"]
    sends: str | None        # in plain words, what leaves the machine and to whom; null when nothing does
    state: Literal["ready", "off", "needs_setup", "degraded", "not_available"]
    reasonCode: str | None
    needsSecret: bool
    connectorId: str | None
    actions: list[ToolAction]


class ToolList(BaseModel):
    tools: list[ToolItem]


@router.get("/tools", response_model=ToolList)
async def list_tools(request: Request) -> ToolList:
    return ToolList(tools=[*await listing.tools(request.app), await _trace_viewer(request.app)])


async def _trace_viewer(app) -> dict:
    viewer = sending.sender(app)
    if viewer is None:
        state, why = "not_available", "mode_restricted"
    elif (found := await viewer.state()) == sending.NOT_CONFIGURED:
        state, why = "needs_setup", "no_secret"
    elif why := viewer.reason(tenancy.current_tenant()):
        state = "degraded" if why == sending.KEYCHAIN else "needs_setup"
    else:
        state, why = ("ready", None) if found == sending.RUNNING else ("off", "not_running")
    return {
        "id": sending.CONNECTOR, "name": "Trace viewer", "group": "developer", "kind": "builtin", "network": "local",
        "summary": "Shows what the assistant did, step by step, as names, counts and times. Never the words.",
        "sends": None, "state": state, "reasonCode": why, "needsSecret": True, "connectorId": sending.CONNECTOR,
        "actions": [{"name": "traces.send", "summary": "Gives the viewer on this machine the records it does not have yet.",
                     "sideEffect": "write", "confirm": "none"}]}
