"""What the assistant can use.

    GET  /v1/tools              each tool with its state and its actions (app/local/tools/listing.py)
    GET  /v1/tools/{id}         one of them: how it is connected and set, its steps, and how it did lately
    POST /v1/tools/{id}/check   ask it for something real, with a fixed public question (app/local/tool_graphs/about.py)

None of them holds a secret, or an argument or a result of the person's.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.local.errors import NotFoundError
from app.local.routers._control import may_change
from app.local.tool_graphs import about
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
    group: Literal["everyday", "knowledge", "calendar", "mail", "places", "web", "developer", "added"]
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


class ToolConnection(BaseModel):
    type: Literal["mcp", "built_in", "helper", "http_api"]
    transport: Literal["stdio", "http", "https", "socket"] | None       # null inside the engine
    server: str | None
    address: str | None             # host and port
    provider: str | None            # who the data comes from
    startedBy: Literal["engine", "somebody_else", "nobody"] | None


class ToolSetting(BaseModel):
    label: str
    value: str | None               # null: not set
    name: str | None                # the engine's setting; null for one that is changed in the app
    choices: list[str]


class ToolStep(BaseModel):
    name: str
    next: list[str]                 # the steps that may follow


class LastCall(BaseModel):
    at: datetime
    status: str
    durationMs: int | None
    errorCode: str | None


class Lately(BaseModel):
    days: int
    calls: int
    worked: int
    typicalMs: int | None
    last: LastCall | None


class ToolPart(BaseModel):
    label: str
    state: Literal["working", "running", "not_answering", "not_installed", "not_running", "not_available", "granted", "not_asked", "denied",
                   "restricted", "write_only", "allowed", "off", "saved", "needed", "refused", "yes", "unknown"]


class ToolSetup(BaseModel):
    """The next thing the person has to do."""

    badge: str
    title: str
    text: str
    command: str | None             # to copy; the engine never runs it
    note: str | None


class ToolExample(BaseModel):
    text: str
    effect: Literal["read", "ask", "does"]      # it only reads; it asks before it adds; it does it at once


class ToolGuide(BaseModel):
    runsOn: str                     # the machine or the provider
    parts: list[ToolPart]
    setup: ToolSetup | None         # null: nothing to do, or `state` and `reasonCode` say it
    examples: list[ToolExample]     # words the assistant answers with this tool
    limits: str | None              # what it never does


class ToolDetail(ToolItem):
    guide: ToolGuide
    connection: ToolConnection
    settings: list[ToolSetting]
    steps: list[ToolStep]           # empty for a tool that answers in one call
    lately: Lately
    checkAsks: str | None           # what a check asks; null: it only looks at the state


class ToolCheck(BaseModel):
    ok: bool
    reasonCode: str | None
    sample: str | None              # the answer to the fixed question, or why there is none
    durationMs: int


@router.get("/tools/{tool_id}", response_model=ToolDetail)
async def one_tool(request: Request, tool_id: str) -> ToolDetail:
    found = await about.about(request.app, tool_id)
    if found is None:
        raise NotFoundError("there is no tool with that id")
    return ToolDetail(**{**found, "guide": asdict(found["guide"]), "connection": vars(found["connection"]),
                         "settings": [{**vars(s), "choices": list(s.choices)} for s in found["settings"]]})


@router.post("/tools/{tool_id}/check", response_model=ToolCheck, dependencies=[Depends(may_change)])
async def check_tool(request: Request, tool_id: str) -> ToolCheck:
    found = await about.check(request.app, tool_id)
    if found is None:
        raise NotFoundError("there is no tool with that id")
    return ToolCheck(**found)
