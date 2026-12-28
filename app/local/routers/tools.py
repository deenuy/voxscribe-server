"""GET /v1/tools: what the assistant can use, each tool with its state and its actions.

The list is app/local/tools/listing.py. It holds no argument, result or secret.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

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
    return ToolList(tools=await listing.tools(request.app))
