"""MCP servers the person adds (VOX-TLS-027): a look before adding, and one tool run by hand.

    POST   /v1/added-connectors/look       what a server offers. Nothing is stored
    GET    /v1/added-connectors            those that were added
    POST   /v1/added-connectors            add one, with the tools the assistant may use
    PATCH  /v1/added-connectors/{id}       another name, or other tools; approves the tools as they are now
    DELETE /v1/added-connectors/{id}       remove it and its key
    POST   /v1/added-connectors/{id}/run   run one of its tools and get what it says

A key is only ever sent in, and is never in an answer. `summary` and `schema` are the server's own words, and `text` is
what it returned: show them as plain text.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from app.local.connectors import added
from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.routers._control import may_change, personal_only
from app.local.tools.runtime import CallContext

router = APIRouter(prefix="/v1/added-connectors", tags=["added connectors"], dependencies=[Depends(personal_only)])

# What a person reads for each reason. Anything else is "it did not answer".
_WHY = {
    "bad_address": "That is not an address of an MCP server. It starts with https://.",
    "needs_https": "An address on the internet has to start with https://. Only a server on the engine's own computer may use http://.",
    "private_address": "That address leads into a private network, so it is not used.",
    "not_found": "There is no server at that address.",
    "credential_refused": "It needs a key, or did not accept this one.",
    "refused": "It refused the engine.",
    "wrong_address": "The server is there, but not at this path. Many end in /mcp.",
    "no_tools": "It answered, and offers no tool the engine can use.",
    "timeout": "It took too long to answer.",
    "too_many": "You already have 30 connectors. Remove one first.",
    "already_there": "You already added this one.",
    "title_missing": "Give it a name.",
    "privacy_offline": "Your privacy setting keeps everything offline. Let tools use the internet first.",
}
_HERE = {"title_missing", "bad_address", "needs_https", "private_address"}


class Look(BaseModel):
    address: str = Field(min_length=1, max_length=500)
    token: str | None = Field(None, max_length=8_000)


class OfferedTool(BaseModel):
    name: str
    summary: str
    readsOnly: bool             # the server says so; nobody has checked it
    enabled: bool               # the assistant may use it
    schema_: dict[str, Any] = Field(alias="schema")


class Offered(BaseModel):
    tools: list[OfferedTool]


class AddedConnector(BaseModel):
    id: str
    title: str
    address: str
    tools: list[OfferedTool]
    reasonCode: str | None      # why the last visit failed
    checkedAt: datetime
    addedAt: datetime


class AddedList(BaseModel):
    connectors: list[AddedConnector]


class NewConnector(Look):
    title: str = Field(min_length=1, max_length=60)
    enabled: list[str] = Field(default_factory=list, max_length=added.MOST_TOOLS)


class Changes(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=60)
    enabled: list[str] | None = Field(None, max_length=added.MOST_TOOLS)


class RunTool(BaseModel):
    tool: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)


class RunResult(BaseModel):
    ok: bool
    text: str
    reasonCode: str | None
    durationMs: int


def _refused(exc: added.NotAdded) -> Exception:
    words = _WHY.get(exc.code, "It did not answer. Try again in a moment.")
    return (InvalidRequestError if exc.code in _HERE else ConflictError)(words)


def _tool(tool: added.AddedTool) -> OfferedTool:
    return OfferedTool(name=tool.name, summary=tool.summary, readsOnly=tool.reads_only, enabled=tool.enabled, schema=tool.schema)


def _view(c: added.Added) -> AddedConnector:
    return AddedConnector(id=c.id, title=c.title, address=c.address, tools=[_tool(t) for t in c.tools], reasonCode=c.reason,
                          checkedAt=c.checked_at, addedAt=c.added_at)


@router.post("/look", response_model=Offered, dependencies=[Depends(may_change)])
async def look(request: Request, body: Look) -> Offered:
    try:
        return Offered(tools=[_tool(t) for t in await added.look(request.app, body.address, body.token or None)])
    except added.NotAdded as exc:
        raise _refused(exc) from None


@router.get("", response_model=AddedList)
async def list_added(request: Request) -> AddedList:
    return AddedList(connectors=[_view(c) for c in await added.AddedConnectors.for_app(request.app).all()])


@router.post("", response_model=AddedConnector, status_code=201, dependencies=[Depends(may_change)])
async def add(request: Request, body: NewConnector) -> AddedConnector:
    try:
        return _view(await added.AddedConnectors.for_app(request.app).add(title=body.title, address=body.address,
                                                                          token=body.token or None, enabled=body.enabled))
    except added.NotAdded as exc:
        raise _refused(exc) from None


@router.patch("/{connector_id}", response_model=AddedConnector, dependencies=[Depends(may_change)])
async def change(request: Request, connector_id: str, body: Changes) -> AddedConnector:
    try:
        found = await added.AddedConnectors.for_app(request.app).change(connector_id, title=body.title, enabled=body.enabled)
    except added.NotAdded as exc:
        raise _refused(exc) from None
    if found is None:
        raise NotFoundError("there is no added connector with that id")
    return _view(found)


@router.delete("/{connector_id}", status_code=204, dependencies=[Depends(may_change)])
async def remove(request: Request, connector_id: str) -> Response:
    if not await added.AddedConnectors.for_app(request.app).remove(connector_id):
        raise NotFoundError("there is no added connector with that id")
    return Response(status_code=204)


@router.post("/{connector_id}/run", response_model=RunResult, dependencies=[Depends(may_change)])
async def run_tool(request: Request, connector_id: str, body: RunTool) -> RunResult:
    if await added.AddedConnectors.for_app(request.app).one(connector_id) is None:
        raise NotFoundError("there is no added connector with that id")
    began = time.monotonic()
    out = await added.call(request.app, connector_id, body.tool, body.arguments, CallContext(session_id=None, turn_id=None), by_person=True)
    return RunResult(ok=out.executed, text=out.result["text"] if out.executed else _WHY.get(out.error_code or "", out.line),
                     reasonCode=out.error_code, durationMs=int((time.monotonic() - began) * 1000))
