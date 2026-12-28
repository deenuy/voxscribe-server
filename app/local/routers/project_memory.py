"""What a project remembers, on its page (app/local/memory_store/projects.py, docs/projects.md).

    GET    /v1/projects/{id}/memory                 a summary, the items with their sources, and what is proposed for forgetting
    POST   /v1/projects/{id}/memory                 the person adds one in their own words
    DELETE /v1/projects/{id}/memory                 forget all of it, now
    POST   /v1/projects/{id}/memory/{item}/keep     not that one: it stays, and is not proposed for a while

One item is changed, confirmed and forgotten with the routes of every remembered item: PATCH, POST .../confirm and DELETE
/v1/memory/{item}. Whether a project learns by itself is `learns` of PATCH /v1/projects/{id}.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from app.local.errors import InvalidRequestError, NotFoundError
from app.local.memory_store import records, service
from app.local.memory_store.projects import ProjectMemory
from app.local.memory_store.voice import fact_of
from app.local.routers._control import cursor_for, may_change, read_cursor
from app.local.routers.ask import in_this_product
from app.local.routers.memory import Kind, MemoryItem, _views
from app.local.store_projects import ProjectStore

router = APIRouter(prefix="/v1/projects/{project_id}/memory", tags=["projects"], dependencies=[Depends(in_this_product)])
_CHANGES = [Depends(may_change)]


class FromSession(BaseModel):
    id: str
    title: str


class ProjectMemoryItem(MemoryItem):
    session: FromSession | None     # the session it came from; null when the person wrote it here, or the session is gone


class KindCounts(BaseModel):
    fact: int
    decision: int
    preference: int
    question: int
    waiting: int                    # quarantined, or in conflict with another one


class ProjectMemoryView(BaseModel):
    learns: bool
    summary: str                    # one line for each kind, in the words that are stored; empty when there is nothing
    counts: KindCounts
    most: int                       # with so many in use nothing more is learned
    items: list[ProjectMemoryItem]
    nextCursor: str | None
    toForget: list[ProjectMemoryItem]   # unused for longest. Empty until the project is nearly full


class NewItem(BaseModel):
    content: str = Field(min_length=1, max_length=400)
    kind: Kind = "fact"


class Forgotten(BaseModel):
    versions: int


async def _views_of(request: Request, memory: ProjectMemory, items: list[records.Item]) -> list[ProjectMemoryItem]:
    titles = await ProjectStore(request.app.state.store.pool).session_titles([i.source_ref for i in items if i.source_ref])
    return [ProjectMemoryItem(**view.model_dump(), session={"id": item.source_ref, "title": titles[item.source_ref]} if item.source_ref in titles else None)
            for view, item in zip(await _views(memory, items), items, strict=True)]


@router.get("", response_model=ProjectMemoryView)
async def view_memory(request: Request, project_id: str, kind: Kind | None = None, q: str | None = Query(None, max_length=200),
                      limit: int = Query(50, ge=1, le=100), cursor: str | None = None) -> ProjectMemoryView:
    project = await ProjectStore(request.app.state.store.pool).get_project(project_id)
    memory = ProjectMemory.for_app(request.app)
    found = await memory.items(scope=records.PROJECT, project_id=project_id, kind=kind, q=(q or "").strip() or None, limit=limit, before=read_cursor(cursor))
    return ProjectMemoryView(
        learns=project["learns"], summary=await memory.summary(project_id), counts=KindCounts(**await memory.counts(project_id)), most=records.PROJECT_ITEMS,
        items=await _views_of(request, memory, found), nextCursor=cursor_for(found[-1].created_at, found[-1].id) if len(found) == limit else None,
        toForget=await _views_of(request, memory, await memory.to_forget(project_id)))


@router.post("", response_model=ProjectMemoryItem, status_code=201, dependencies=_CHANGES)
async def add_item(request: Request, project_id: str, body: NewItem) -> ProjectMemoryItem:
    """The person's own words. They replace what VoxScribe worked out about the same thing."""
    content = " ".join(body.content.replace("\x00", "").split())
    if not content:
        raise InvalidRequestError("content: is empty")
    subject, predicate = fact_of(content)
    try:
        item = await service.remember(request.app, records.NewItem(
            scope=records.PROJECT, project_id=project_id, type=records.SEMANTIC, kind=body.kind, content=content, source_kind=records.OWNER,
            subject=subject, predicate=predicate))
    except records.MemoryRefused:
        raise NotFoundError("there is no project with that id") from None
    return (await _views_of(request, ProjectMemory.for_app(request.app), [item]))[0]


@router.delete("", response_model=Forgotten, dependencies=_CHANGES)
async def forget_all(request: Request, project_id: str) -> Forgotten:
    """Every item and every version, now. The sessions, files and instructions stay."""
    await ProjectStore(request.app.state.store.pool).get_project(project_id)
    return Forgotten(versions=await ProjectMemory.for_app(request.app).forget_all(project_id))


@router.post("/{item_id}/keep", status_code=204, dependencies=_CHANGES)
async def keep_item(request: Request, project_id: str, item_id: str) -> Response:
    if not await ProjectMemory.for_app(request.app).keep(project_id, item_id):
        raise NotFoundError("there is no remembered item with that id in this project")
    return Response(status_code=204)
