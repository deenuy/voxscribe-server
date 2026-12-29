"""Notes on what the person talked about with Vox (VOX-PSN-005, app/local/notes/). Personal product only.

    GET    /v1/notes                  the switch, and every note, the newest first
    PUT    /v1/notes/switch           on: conversations from now on. off: no new note is made. `forget`: and those that are there go
    PATCH  /v1/notes/{kind}/{ref}     in the person's own words. It is not written over
    DELETE /v1/notes/{kind}/{ref}     gone, and nothing more of that conversation is noted
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.local.errors import NotFoundError
from app.local.notes.store import KEPT_DAYS, NOTE_CHARS, Notes
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/notes", tags=["notes"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
Kind = Literal["ask", "voice"]


class NoteOut(BaseModel):
    kind: Kind
    ref: str                    # ask: the thread; voice: the conversation
    at: datetime
    note: str
    edited: bool


class NotesOut(BaseModel):
    on: bool
    since: datetime | None
    keptDays: int = KEPT_DAYS
    items: list[NoteOut]


class Switch(BaseModel):
    on: bool
    forget: bool = False


class Text(BaseModel):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2), Field(max_length=NOTE_CHARS)]


async def _page(app) -> NotesOut:
    store = Notes.for_app(app)
    since = await store.since()
    return NotesOut(on=since is not None, since=since, items=[NoteOut(kind=n.kind, ref=n.ref, at=n.at, note=n.note, edited=n.edited) for n in await store.all()])


@router.get("", response_model=NotesOut)
async def page(request: Request) -> NotesOut:
    return await _page(request.app)


@router.put("/switch", response_model=NotesOut, dependencies=_CHANGES)
async def switch(request: Request, body: Switch) -> NotesOut:
    store = Notes.for_app(request.app)
    await store.turn(body.on)
    if body.forget and not body.on:
        await store.remove_all()
    return await _page(request.app)


@router.patch("/{kind}/{ref}", status_code=204, dependencies=_CHANGES)
async def change(request: Request, kind: Kind, ref: str, body: Text) -> Response:
    if not await Notes.for_app(request.app).change(kind, ref, body.note):
        raise NotFoundError("there is no such note")
    return Response(status_code=204)


@router.delete("/{kind}/{ref}", status_code=204, dependencies=_CHANGES)
async def remove(request: Request, kind: Kind, ref: str) -> Response:
    await Notes.for_app(request.app).remove(kind, ref)
    return Response(status_code=204)
