"""What the assistant can use.

    GET  /v1/tools              each tool with its state and its actions (app/local/tools/listing.py)
    GET  /v1/tools/{id}         one of them: how it is connected and set, its steps, and how it did lately
    GET  /v1/tools/{id}/now     what is there at this moment, from the person's own data
    POST /v1/tools/{id}/setup   the engine's part of the next step: it opens a window on its own computer
    GET  /v1/tools/{id}/changes what its server changed since it was approved; POST approves one version
    POST /v1/tools/{id}/check   ask it for something real, with a fixed public question (app/local/tool_pages/)

None of them holds a secret. Only `now` holds entries of the person's, and it is for them.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, TypeAdapter

from app.local.cards import AnyCard
from app.local.connectors.approval import NotApproved
from app.local.errors import ConflictError, NotFoundError
from app.local.routers._control import may_change
from app.local.tool_pages import page
from app.local.tool_pages.contracts import Effect, Icon, Kind, PartState, Transport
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
    type: Kind
    transport: Transport | None                                         # null inside the engine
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
    """Something that has to work, by itself. `state` is a code."""

    label: str
    state: PartState


class ToolSetup(BaseModel):
    """The next thing the person has to do."""

    badge: str
    title: str
    text: str
    command: str | None             # to copy, for one who would rather do it by hand
    note: str | None
    action: str | None              # what a button says for POST .../setup; null: there is nothing the engine can do
    done: str | None                # what to say once it did
    review: bool                    # there is a change to look at: GET .../changes


class ToolExample(BaseModel):
    """Words the assistant answers with this tool, for POST /v1/voice/turns."""

    text: str
    effect: Effect                  # read: it only reads; ask: it asks before it does it; does: it does it at once
    available: bool
    icon: Icon | None               # what kind of question it is, for a small mark beside it


class ToolAbility(BaseModel):
    name: str                       # as in `actions`
    title: str | None
    available: bool                 # one half of a tool can work without the other
    reasonCode: str | None


class ToolGuide(BaseModel):
    runsOn: str                     # the machine or the provider
    parts: list[ToolPart]
    setup: ToolSetup | None         # null: nothing to do, or `state` and `reasonCode` say it
    can: list[ToolAbility]
    examples: list[ToolExample]
    placeholder: str                # what the empty field on the page says
    limits: str                     # what it never does


class ToolDetail(ToolItem):
    guide: ToolGuide
    connection: ToolConnection
    settings: list[ToolSetting]
    steps: list[ToolStep]           # empty for a tool that answers in one call
    lately: Lately
    checkAsks: str | None           # what a check asks; null: it only looks at the state


class CheckedPart(BaseModel):
    """One real, harmless use. `sample` is a count, or the answer to a public question."""

    label: str
    ok: bool
    reasonCode: str | None
    sample: str | None
    durationMs: int


class ToolCheck(BaseModel):
    ok: bool                        # every part the person allowed answered
    parts: list[CheckedPart]
    reasonCode: str | None
    sample: str | None              # the answer to the fixed question, or why there is none
    durationMs: int


@router.get("/tools/{tool_id}", response_model=ToolDetail)
async def one_tool(request: Request, tool_id: str) -> ToolDetail:
    found = await page.about(request.app, tool_id)
    if found is None:
        raise NotFoundError("there is no tool with that id")
    return TypeAdapter(ToolDetail).validate_python(found, from_attributes=True)


class ToolNow(BaseModel):
    label: str
    card: AnyCard | None      # null: reasonCode says why it could not be read
    empty: str                      # what to say when there is nothing
    reasonCode: str | None


class ToolNowList(BaseModel):
    items: list[ToolNow]


class SetupDone(BaseModel):
    ok: bool


@router.get("/tools/{tool_id}/now", response_model=ToolNowList)
async def tool_now(request: Request, tool_id: str) -> ToolNowList:
    """The person's own entries at this moment, for them. Empty for a tool that has none or cannot be used now."""
    found = await page.now(request.app, tool_id)
    if found is None:
        raise NotFoundError("there is no tool with that id")
    return TypeAdapter(ToolNowList).validate_python({"items": found}, from_attributes=True)


@router.post("/tools/{tool_id}/setup", response_model=SetupDone, dependencies=[Depends(may_change)])
async def set_up_tool(request: Request, tool_id: str) -> SetupDone:
    """Do the engine's part of the next step: open a window on its own computer. It installs and allows nothing."""
    done = await page.act(request.app, tool_id)
    if done is None:
        raise NotFoundError("there is no tool with that id")
    return SetupDone(ok=done)


class ToolChangeLine(BaseModel):
    where: str
    before: str | None              # null: it is new, or the earlier words were not kept
    now: str | None                 # null: it is gone


class ToolChange(BaseModel):
    """A tool that its server changed since it was approved. It is not called until the person approves this version."""

    tool: str
    title: str | None
    remote: str                     # what the server calls it
    digest: str                     # of the version shown here; an approval names it
    onlyReads: bool                 # false: it cannot be approved here
    beforeKept: bool                # false: only a fingerprint of the approved version is known, so `now` is all of it
    changes: list[ToolChangeLine]   # the server's words: show them as plain text


class ToolChanges(BaseModel):
    tools: list[ToolChange]


class Approval(BaseModel):
    tool: str = Field(max_length=64)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


_NOT_APPROVED = {"another_version": "It changed again since you looked. Look at it once more.",
                 "not_read_only": "It no longer says that it only reads, so it cannot be approved here.",
                 "nothing_to_approve": "There is nothing to approve."}


@router.get("/tools/{tool_id}/changes", response_model=ToolChanges)
async def tool_changes(request: Request, tool_id: str) -> ToolChanges:
    found = await page.changes(request.app, tool_id)
    if found is None:
        raise NotFoundError("there is no tool with that id")
    return TypeAdapter(ToolChanges).validate_python({"tools": found}, from_attributes=True)


@router.post("/tools/{tool_id}/changes", response_model=ToolChanges, dependencies=[Depends(may_change)])
async def approve_change(request: Request, tool_id: str, body: Approval) -> ToolChanges:
    """The person's approval of one version of one tool. What is left to approve comes back."""
    if tool_id not in page.PROFILES:
        raise NotFoundError("there is no tool with that id")
    try:
        await page.approve(request.app, tool_id, body.tool, body.digest)
    except NotApproved as exc:
        raise ConflictError(_NOT_APPROVED[exc.code]) from None
    return await tool_changes(request, tool_id)


class Look(BaseModel):
    action: str = Field(max_length=64)
    arguments: dict[str, str | int | None] = Field(max_length=8)


class Looked(BaseModel):
    """A tool's answer as data, for somebody who wants to see it. It is outside text: show it as plain text."""

    action: str
    arguments: dict[str, str | int | None]
    status: str
    reasonCode: str | None
    answer: dict | None
    durationMs: int


@router.post("/tools/{tool_id}/look", response_model=Looked, dependencies=[Depends(may_change)])
async def look_at_tool(request: Request, tool_id: str, body: Look) -> Looked:
    """One call of a tool that only reads. Any other is not found here."""
    found = await page.look(request.app, tool_id, body.action, body.arguments)
    if found is None:
        raise NotFoundError("there is no reading tool with that name")
    return Looked.model_validate(found)


@router.post("/tools/{tool_id}/check", response_model=ToolCheck, dependencies=[Depends(may_change)])
async def check_tool(request: Request, tool_id: str) -> ToolCheck:
    found = await page.check(request.app, tool_id)
    if found is None:
        raise NotFoundError("there is no tool with that id")
    return TypeAdapter(ToolCheck).validate_python(found, from_attributes=True)
