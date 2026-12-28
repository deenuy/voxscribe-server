"""What the agents remember, and the owner's controls over it (VOX-CTL-005, ADR 0006): list, search,
correct, confirm, delete, export, and the grants that share it.

`content` is the owner's own data and is returned to them as plain text; what came from outside
carries trust `external_untrusted`. Every call here leaves a memory event with no remembered word in
it, a view included. The rules are the store's (app/local/memory_store/store.py).
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.memory_store import records
from app.local.memory_store.store import MemoryStore
from app.local.routers._control import cursor_for, may_change, read_cursor

router = APIRouter(prefix="/v1/memory", tags=["memory"])

Scope = Literal["person", "tenant", "agent", "shared", "session"]
ItemType = Literal["episodic", "semantic", "procedural", "pinned_profile"]
Trust = Literal["owner_asserted", "user_stated", "agent_inferred", "external_untrusted"]
ItemState = Literal["active", "quarantined", "conflict", "superseded"]


class MemoryVersion(BaseModel):
    id: str
    content: str
    trust: Trust
    agent: str | None
    createdAt: datetime
    validFrom: datetime
    validTo: datetime | None


class Contradicted(BaseModel):
    id: str
    content: str


class MemoryItem(MemoryVersion):
    scope: Scope
    type: ItemType
    sourceKind: str
    sourceRef: str | None
    supersedesId: str | None
    state: ItemState
    versions: list[MemoryVersion]       # the ones it replaced, newest first
    conflictsWith: Contradicted | None  # for state conflict: the item in use that it contradicts


class MemoryList(BaseModel):
    items: list[MemoryItem]
    nextCursor: str | None


class Correction(BaseModel):
    content: str = Field(min_length=1, max_length=records.MAX_CONTENT_CHARS)


class MemoryGrant(BaseModel):
    id: str
    grantor: str
    grantee: str
    agent: str                  # whose items are shared
    type: ItemType | None       # only this type; null for every type but routines
    ownerApproved: bool
    state: Literal["active", "expired", "revoked"]
    createdAt: datetime
    expiresAt: datetime
    revokedAt: datetime | None


class UsedItem(BaseModel):
    id: str
    content: str | None                     # null once it was deleted
    state: ItemState | Literal["deleted"]   # as it is now, not as it was when it was used


class MemoryUse(BaseModel):
    agent: str                              # the role; `engine` for an answer in a conversation
    looked: bool
    rule: str                               # why, a code of app/local/memory_store/when.py
    found: int                              # what the search brought back, before the choice
    items: list[UsedItem]
    at: datetime


class MemoryUses(BaseModel):
    uses: list[MemoryUse]


class GrantList(BaseModel):
    grants: list[MemoryGrant]


def _version(item: records.Item) -> dict:
    return {"id": item.id, "content": item.content, "trust": item.trust, "agent": item.written_by,
            "createdAt": item.created_at, "validFrom": item.valid_from, "validTo": item.valid_to}


async def _views(store: MemoryStore, items: list[records.Item]) -> list[MemoryItem]:
    versions, against = await store.earlier_versions(items), await store.contradicted(items)
    return [MemoryItem(**_version(item), scope=item.scope, type=item.type, sourceKind=item.source_kind,
                       sourceRef=item.source_ref, supersedesId=item.supersedes_id, state=item.state,
                       versions=[MemoryVersion(**_version(v)) for v in versions[item.id]],
                       conflictsWith=(Contradicted(id=other.id, content=other.content)
                                      if (other := against.get(item.id)) else None)) for item in items]


@router.get("", response_model=MemoryList)
async def list_memory(request: Request, scope: Scope | None = None, type: ItemType | None = None,
                      trust: Trust | None = None, q: str | None = Query(None, max_length=200),
                      state: ItemState | None = None, limit: int = Query(50, ge=1, le=100),
                      cursor: str | None = None) -> MemoryList:
    """Newest first. `q` finds items that hold all its words. Without `state`, every item but earlier
    versions, which come under the item that replaced them. A full page has a cursor; the page after the
    last item is empty."""
    store = MemoryStore.for_app(request.app)
    found = await store.items(scope=scope, type=type, trust=trust, q=(q or "").strip() or None, state=state,
                              limit=limit, before=read_cursor(cursor))
    return MemoryList(items=await _views(store, found),
                      nextCursor=cursor_for(found[-1].created_at, found[-1].id) if len(found) == limit else None)


@router.get("/export", response_class=JSONResponse)
async def export_memory(request: Request, person: str | None = Query(None, max_length=200)) -> JSONResponse:
    """A JSON download of the items with every version, the grants and the memory events; with
    `person`, that person's items and events."""
    exported = await MemoryStore.for_app(request.app).export(person)
    return JSONResponse(jsonable_encoder({"exportedAt": datetime.now(UTC), **exported}),
                        headers={"Content-Disposition": 'attachment; filename="voxscribe-memory.json"'})


@router.get("/uses", response_model=MemoryUses)
async def list_uses(request: Request, turnId: str | None = Query(None, max_length=64),
                    runId: str | None = Query(None, max_length=64)) -> MemoryUses:
    """When memory was looked at for one answer or one run, and what was used. An answer that a rule gave
    without coming to that question has none."""
    if (turnId is None) == (runId is None):
        raise InvalidRequestError("give either turnId or runId")
    found = await MemoryStore.for_app(request.app).uses(turn_id=turnId, run_id=runId)
    return MemoryUses(uses=[MemoryUse(
        agent=use.agent, looked=use.looked, rule=use.rule, found=use.found, at=use.at,
        items=[UsedItem(id=i, content=items[i].content if i in items else None,
                        state=items[i].state if i in items else "deleted") for i in use.item_ids])
        for use, items in found])


@router.get("/grants", response_model=GrantList)
async def list_grants(request: Request) -> GrantList:
    """Every grant, those that ended too."""
    now = datetime.now(UTC)
    return GrantList(grants=[MemoryGrant(
        id=g.id, grantor=g.grantor, grantee=g.grantee, agent=g.scope_filter["agent"],
        type=g.scope_filter.get("type"), ownerApproved=g.owner_approved, state=g.state(now),
        createdAt=g.created_at, expiresAt=g.expires_at, revokedAt=g.revoked_at)
        for g in await MemoryStore.for_app(request.app).grants()])


@router.delete("/grants/{grant_id}", status_code=204, dependencies=[Depends(may_change)])
async def revoke_grant(request: Request, grant_id: str) -> Response:
    """End a grant now. One that has already ended: 204 again."""
    if not await MemoryStore.for_app(request.app).revoke(grant_id):
        raise NotFoundError("there is no grant with that id")
    return Response(status_code=204)


async def _changed(store: MemoryStore, change) -> MemoryItem:
    try:
        item = await change
    except records.MemoryRefused as exc:
        if exc.code == "content_length":
            raise InvalidRequestError("content: is empty or too long") from None
        raise ConflictError("this is an earlier version; change the one that replaced it") from None
    if item is None:
        raise NotFoundError("there is no remembered item with that id")
    return (await _views(store, [item]))[0]


@router.patch("/{item_id}", response_model=MemoryItem, dependencies=[Depends(may_change)])
async def correct_item(request: Request, item_id: str, body: Correction) -> MemoryItem:
    """A new version in the owner's words; the old one is kept under it and no longer used."""
    store = MemoryStore.for_app(request.app)
    return await _changed(store, store.correct(item_id, body.content))


@router.post("/{item_id}/confirm", response_model=MemoryItem, dependencies=[Depends(may_change)])
async def confirm_item(request: Request, item_id: str) -> MemoryItem:
    """The owner accepts an item that was quarantined, untrusted or in conflict."""
    store = MemoryStore.for_app(request.app)
    return await _changed(store, store.confirm(item_id))


@router.delete("/{item_id}", status_code=204, dependencies=[Depends(may_change)])
async def delete_item(request: Request, item_id: str) -> Response:
    """Forget an item and every version of it, now."""
    if not await MemoryStore.for_app(request.app).delete(item_id):
        raise NotFoundError("there is no remembered item with that id")
    return Response(status_code=204)
