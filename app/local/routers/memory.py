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

from app.local import memory_service
from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.memory_store import noticed, profile, records
from app.local.memory_store.store import MemoryStore
from app.local.routers._control import cursor_for, may_change, read_cursor

router = APIRouter(prefix="/v1/memory", tags=["memory"])

Scope = Literal["person", "tenant", "agent", "shared", "session", "project"]
Kind = Literal["fact", "decision", "preference", "question"]
ItemType = Literal["episodic", "semantic", "procedural", "pinned_profile"]
Trust = Literal["owner_asserted", "user_stated", "agent_inferred", "external_untrusted"]
ItemState = Literal["active", "quarantined", "conflict", "superseded"]
About = Literal["preference", "person", "goal", "fact", "constraint", "event"]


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
    projectId: str | None           # for scope project: whose it is
    kind: Kind | None
    about: About = "fact"           # what kind of thing it is, read from its words (memory_service.about_of)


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


class GrantList(BaseModel):
    grants: list[MemoryGrant]


def _version(item: records.Item) -> dict:
    return {"id": item.id, "content": item.content, "trust": item.trust, "agent": item.written_by,
            "createdAt": item.created_at, "validFrom": item.valid_from, "validTo": item.valid_to}


async def _views(store: MemoryStore, items: list[records.Item]) -> list[MemoryItem]:
    versions, against = await store.earlier_versions(items), await store.contradicted(items)
    return [MemoryItem(**_version(item), scope=item.scope, type=item.type, sourceKind=item.source_kind,
                       sourceRef=item.source_ref, supersedesId=item.supersedes_id, state=item.state,
                       projectId=item.project_id, kind=item.kind, about=memory_service.about_of(item),
                       versions=[MemoryVersion(**_version(v)) for v in versions[item.id]],
                       conflictsWith=(Contradicted(id=other.id, content=other.content)
                                      if (other := against.get(item.id)) else None)) for item in items]


@router.get("", response_model=MemoryList)
async def list_memory(request: Request, scope: Scope | None = None, type: ItemType | None = None,
                      trust: Trust | None = None, q: str | None = Query(None, max_length=200),
                      state: ItemState | None = None, limit: int = Query(50, ge=1, le=100),
                      cursor: str | None = None, about: About | None = None) -> MemoryList:
    """Newest first. `q` finds items that hold all its words. Without `state`, every item but earlier
    versions, which come under the item that replaced them. What projects remember is on their own pages, and
    here only with `scope=project`. A full page has a cursor; the page after the
    last item is empty."""
    store = MemoryStore.for_app(request.app)
    found = await store.items(scope=scope, type=type, trust=trust, q=(q or "").strip() or None, state=state,
                              limit=limit, before=read_cursor(cursor))
    return MemoryList(items=[v for v in await _views(store, found) if about is None or v.about == about],     # of this page: one may be short
                      nextCursor=cursor_for(found[-1].created_at, found[-1].id) if len(found) == limit else None)


@router.get("/export", response_class=JSONResponse)
async def export_memory(request: Request, person: str | None = Query(None, max_length=200)) -> JSONResponse:
    """A JSON download of the items with every version, the grants, the memory events and which answers used an item; with
    `person`, that person's items and the rows that name them."""
    exported = await MemoryStore.for_app(request.app).export(person)
    return JSONResponse(jsonable_encoder({"exportedAt": datetime.now(UTC), **exported}),
                        headers={"Content-Disposition": 'attachment; filename="voxscribe-memory.json"'})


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


class Remembered(BaseModel):
    content: str = Field(min_length=1, max_length=records.MAX_CONTENT_CHARS)


class CoreProfile(BaseModel):
    on: bool                        # shared memory is switched on for this engine
    version: int = 0
    text: str = ""                  # as a model is given it for a spoken turn
    itemIds: list[str] = []
    builtAt: datetime | None = None


class MemorySettings(BaseModel):
    autoExtract: Literal["off", "suggest", "on"] = "off"
    retentionDays: int | None = Field(None, ge=1, le=3650)


@router.post("", response_model=MemoryItem, status_code=201, dependencies=[Depends(may_change)])
async def add_item(request: Request, body: Remembered) -> MemoryItem:
    """Something the owner writes down themselves. In use at once, unless the scan holds it back for their yes."""
    try:
        item = await memory_service.remember(request.app, body.content)
    except records.MemoryRefused as exc:
        raise InvalidRequestError(f"content: not kept ({exc.code})") from None
    return (await _views(MemoryStore.for_app(request.app), [item]))[0]


@router.get("/profile", response_model=CoreProfile)
async def core_profile(request: Request) -> CoreProfile:
    """The little about the person that every answer is given, as it was last made, and the items it rests on."""
    if not profile.on(request.app):
        return CoreProfile(on=False)
    await profile.get(request.app)
    row = await profile.row(request.app) or {}
    return CoreProfile(on=True, version=row.get("version", 0), text=row.get("text", ""), itemIds=[str(i) for i in row.get("itemIds") or []], builtAt=row.get("builtAt"))


@router.get("/settings", response_model=MemorySettings)
async def read_settings(request: Request) -> MemorySettings:
    mode, days = await noticed.Noticed.for_app(request.app).mode()
    return MemorySettings(autoExtract=mode, retentionDays=days)


@router.put("/settings", response_model=MemorySettings, dependencies=[Depends(may_change)])
async def write_settings(request: Request, body: MemorySettings) -> MemorySettings:
    """How Vox learns: not at all, by asking for a yes, or by keeping what it noticed in the person's own words. And after how
    many days what it kept by itself is removed. Health, money and what opens something always wait for a yes."""
    mode, days = await noticed.Noticed.for_app(request.app).set_mode(body.autoExtract, body.retentionDays)
    if days:
        await memory_service.purge_daily(request.app)
    return MemorySettings(autoExtract=mode, retentionDays=days)


@router.post("/{item_id}/approve", response_model=MemoryItem, dependencies=[Depends(may_change)])
async def approve_item(request: Request, item_id: str) -> MemoryItem:
    """The owner's yes to something that waits. The same as confirm."""
    store = MemoryStore.for_app(request.app)
    return await _changed(store, store.confirm(item_id))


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
