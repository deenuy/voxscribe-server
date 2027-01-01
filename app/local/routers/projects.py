"""Projects (app/local/store_projects.py, docs/projects.md).

    GET    /v1/projects                                 the list, the pinned ones first; `query`, `sort`, `archived`
    POST   /v1/projects                                 a new one
    GET    /v1/projects/{id}                            one, with its instructions and what is in it, counted
    PATCH  /v1/projects/{id}                            name, description, instructions, pinned, archived, learns
    DELETE /v1/projects/{id}                            it, its instructions, sessions and memory. Its context stays
    GET    /v1/projects/{id}/sessions                   its conversations with Ask, the newest first. POST /v1/ask with its
                                                        `projectId` begins one, GET /v1/ask/threads/{id} reads one
    GET    /v1/projects/{id}/context                    its files, recordings and ideas, with how far each is read
    POST   /v1/projects/{id}/context                    one more: by id, or a file, folder or link by its address
    DELETE /v1/projects/{id}/context/{kind}/{item}      out of the project. Nothing is deleted
    GET    /v1/projects/{id}/reminders                  reminders set in it that are still to come; POST sets one

Everything under a project's id but the project itself is for the personal and the IdeaScribe product, as Ask is.
"""
from __future__ import annotations

import uuid
from datetime import UTC
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from app.local import events, forget_conversation
from app.local.ask.store import AskStore
from app.local.context import device_zone
from app.local.errors import InvalidRequestError
from app.local.models import CreateSourceRequest, _clean
from app.local.routers._control import may_change
from app.local.routers.ask import in_this_product
from app.local.routers.reminders import ReminderItem, ReminderList, _now, _view
from app.local.routers.sources import create_source
from app.local.store_projects import FILE, ProjectStore
from app.local.voice import reminder_store as rs

router = APIRouter(prefix="/v1/projects", tags=["projects"])
_CHANGES = [Depends(may_change)]
_HERE = [Depends(in_this_product)]


class ProjectItem(BaseModel):
    id: str
    name: str
    description: str | None
    parentId: str | None
    createdAt: str
    updatedAt: str
    lastActivityAt: str             # the newest of a change, a session and something added
    pinned: bool
    archivedAt: str | None
    ideaCount: int


class ProjectCounts(BaseModel):
    sessions: int
    files: int
    recordings: int
    ideas: int
    reminders: int                  # still to come
    memory: int                     # remembered items, what waits for the person included


class Project(ProjectItem):
    instructions: str
    learns: bool                    # what to remember is proposed from a session that is over
    counts: ProjectCounts


class ProjectList(BaseModel):
    items: list[ProjectItem]
    nextCursor: str | None


class CreateProjectRequest(BaseModel):
    name: str = Field(max_length=120)
    description: str | None = Field(None, max_length=5000)
    parentId: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return _clean(v, field="name")


class UpdateProjectRequest(BaseModel):
    name: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=5000)
    instructions: str | None = Field(None, max_length=8000)
    pinned: bool | None = None
    archived: bool | None = None
    learns: bool | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return _clean(v, field="name")


ContextKind = Literal["file", "recording", "idea"]


class ContextItem(BaseModel):
    kind: ContextKind               # `file` is any source: a file, a folder, a link
    id: str
    name: str
    sourceKind: str | None          # file, folder, url, drive
    state: str                      # queued, indexing, ready, error
    error: str | None
    passages: int | None            # how many pieces of it can be searched
    bytes: int | None
    addedAt: str | None


class ContextList(BaseModel):
    items: list[ContextItem]


class AddContext(BaseModel):
    """What there is already by its `id`; a new source by `sourceKind` and `uri`, as POST /v1/sources takes them."""

    kind: ContextKind = FILE
    id: str | None = Field(None, max_length=200)
    sourceKind: Literal["file", "folder", "url", "drive"] | None = None
    uri: str | None = Field(None, max_length=4000)


class Session(BaseModel):
    id: str                         # its thread
    title: str                      # its first question
    questions: int
    at: str


class SessionList(BaseModel):
    items: list[Session]
    nextCursor: str | None


class NewReminder(BaseModel):
    text: str = Field(max_length=200)
    dueAt: AwareDatetime

    @field_validator("text")
    @classmethod
    def _text(cls, v):
        return " ".join((_clean(v) or "").split())


def _store(request: Request) -> ProjectStore:
    return ProjectStore(request.app.state.store.pool)


async def _there(request: Request, project: str) -> dict:
    """The project, or a 404."""
    return await _store(request).get_project(project)


@router.get("", response_model=ProjectList)
async def list_projects(request: Request, limit: int = 25, cursor: str | None = None, query: str = Query("", max_length=200),
                        sort: Literal["recent", "name", "created"] = "recent", archived: bool = False) -> ProjectList:
    found, after = await _store(request).list_projects(max(1, min(limit, 200)), cursor, query=query, sort=sort, archived=archived)
    return ProjectList.model_validate({"items": found, "nextCursor": after})


@router.post("", status_code=201, response_model=Project)
async def create_project(request: Request, body: CreateProjectRequest) -> Project:
    made = await _store(request).create_project(f"proj_{str(uuid.uuid4())[:8]}", body.name, body.description, body.parentId)
    events.publish("project.update", made)
    return Project.model_validate(made)


@router.get("/{project_id}", response_model=Project)
async def get_project(request: Request, project_id: str) -> Project:
    return Project.model_validate(await _there(request, project_id))


@router.patch("/{project_id}", response_model=Project)
async def update_project(request: Request, project_id: str, body: UpdateProjectRequest) -> Project:
    """Only what is sent changes. An empty description or null takes it away."""
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k == "description"}
    await _there(request, project_id)
    changed = await _store(request).update_project(project_id, **changes)
    events.publish("project.update", changed)
    return Project.model_validate(changed)


@router.delete("/{project_id}", status_code=204)
async def delete_project(request: Request, project_id: str) -> Response:
    """For good, each of its sessions with all that belongs to it (app/local/forget_conversation.py). An answer that is being made in it is stopped first."""
    store = _store(request)
    await store.may_go(project_id)
    for thread in await store.threads(project_id):
        await forget_conversation.delete(request.app, thread=thread)
    await store.delete_project(project_id)
    events.publish("project.update", {"id": project_id, "deleted": True})
    return Response(status_code=204)


# ── its sessions ─────────────────────────────────────────────────────────────


@router.get("/{project_id}/sessions", response_model=SessionList, dependencies=_HERE)
async def list_sessions(request: Request, project_id: str, limit: int = Query(20, ge=1, le=100), cursor: str | None = None) -> SessionList:
    if cursor is not None and not cursor.isdecimal():
        raise InvalidRequestError("cursor: not one this engine gave")
    await _there(request, project_id)
    begin = int(cursor or 0)
    found = await AskStore(request.app.state.store.pool).sessions(project_id, limit + 1, begin)
    return SessionList.model_validate({"items": found[:limit], "nextCursor": str(begin + limit) if len(found) > limit else None})


# ── its context ──────────────────────────────────────────────────────────────


@router.get("/{project_id}/context", response_model=ContextList, dependencies=_HERE)
async def list_context(request: Request, project_id: str) -> ContextList:
    await _there(request, project_id)
    return ContextList.model_validate({"items": await _store(request).context(project_id)})


@router.post("/{project_id}/context", response_model=ContextList, status_code=201, dependencies=[*_HERE, *_CHANGES])
async def add_context(request: Request, project_id: str, body: AddContext) -> ContextList:
    """A file or link that VoxScribe has already is not added twice: the one that is there becomes part of the project."""
    store = _store(request)
    await _there(request, project_id)
    key = body.id
    if key is None:
        if body.kind != FILE or not (body.sourceKind and body.uri):
            raise InvalidRequestError("an id is needed, or a sourceKind with its uri")
        key = await store.source_at(body.sourceKind, body.uri) or (await create_source(request, CreateSourceRequest(kind=body.sourceKind, uri=body.uri)))["id"]
    await store.add(project_id, body.kind, key)
    events.publish("project.update", await _there(request, project_id))
    return ContextList.model_validate({"items": await store.context(project_id)})


@router.delete("/{project_id}/context/{kind}/{item_id}", status_code=204, dependencies=[*_HERE, *_CHANGES])
async def remove_context(request: Request, project_id: str, kind: ContextKind, item_id: str) -> Response:
    await _store(request).take_out(project_id, kind, item_id)
    return Response(status_code=204)


# ── reminders set in it ──────────────────────────────────────────────────────


@router.get("/{project_id}/reminders", response_model=ReminderList, dependencies=_HERE)
async def list_reminders(request: Request, project_id: str) -> ReminderList:
    await _there(request, project_id)
    found = await rs.ReminderStore.for_pool(request.app.state.store.pool).list_scheduled(rs.KIND_REMINDER, project_id=project_id)
    return ReminderList(items=[_view(i) for i in found])


@router.post("/{project_id}/reminders", response_model=ReminderItem, status_code=201, dependencies=[*_HERE, *_CHANGES])
async def set_reminder(request: Request, project_id: str, body: NewReminder) -> ReminderItem:
    """An ordinary reminder of the person's, told like every other one and cancelled with DELETE /v1/reminders/{id}. The
    button on the screen, with the words and the time beside it, is the yes."""
    await _there(request, project_id)
    now = _now(request)
    if body.dueAt.astimezone(UTC) <= now:
        raise InvalidRequestError("dueAt: that time has passed")
    item = await rs.ReminderStore.for_pool(request.app.state.store.pool).add(
        kind=rs.KIND_REMINDER, text=body.text, fire_at=body.dueAt, time_zone=device_zone(request.app.state.settings), created_at=now, project_id=project_id)
    if (scheduler := getattr(request.app.state, "due_scheduler", None)) is not None:
        scheduler.notify()
    return _view(item)
