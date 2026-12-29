"""Long work and its pages (VOX-WRK, app/local/ask/work/). Personal product only.

    GET    /v1/works?thread=         what goes on and what was done, the newest first
    GET    /v1/works/{id}            one, with its steps
    POST   /v1/works/{id}/stop       end it. What it made until then is kept for `again`
    POST   /v1/works/{id}/again      go on after the last step that was done
    DELETE /v1/works/{id}            its record. Its pages stay, and it has to have ended
    GET    /v1/pages                 the pages, the pinned first; `query` looks in titles and summaries
    GET    /v1/pages/{id}            one, as blocks that the app draws
    PUT    /v1/pages/{id}/pin
    DELETE /v1/pages/{id}            for good
    GET    /v1/pages/{id}/markdown   the same page as text

One is begun by words only, in Ask. The text of a page is partly from outside: it is shown as text and never as HTML.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from app.local.ask.work import blocks
from app.local.ask.work import store as s
from app.local.ask.work.lane import Lane
from app.local.errors import ConflictError, NotFoundError
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1", tags=["work"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
Kind = Literal["ideas", "report", "prd", "prototype", "spec", "launch"]
WorkKind = Literal[Kind, "skill"]           # a work that is done as a skill says ends in pages of the kinds above


class PageCard(BaseModel):
    id: str
    kind: Kind
    title: str
    summary: str
    contents: list[str]             # the titles of its sections
    pinned: bool
    threadId: str
    workId: str | None
    createdAt: str


class PageSource(BaseModel):
    n: int
    title: str
    url: str
    site: str
    opened: bool                    # false: only its excerpt in the search was read
    date: str | None = None


class PageChecks(BaseModel):
    statements: int = 0             # that were written from sources
    backed: int = 0                 # of them on the page, because the source says so
    leftOut: int = 0
    numbers: int = 0
    numbersBacked: int = 0
    estimates: int = 0              # numbers of ours, marked as such
    caveats: list[str] = []
    measured: dict[str, float] = {} # what code measured of the whole work, each a share of 1 (app/local/ask/work/quality.py)


class Page(PageCard):
    blocks: list[dict[str, Any]]    # app/local/ask/work/blocks.py says which there are
    sources: list[PageSource]
    checks: PageChecks
    related: list[PageCard]


class PageList(BaseModel):
    items: list[PageCard]


class WorkStep(BaseModel):
    text: str
    state: Literal["done", "now", "next", "failed"]
    ms: int | None = None


class Work(BaseModel):
    id: str
    kind: WorkKind
    title: str
    state: Literal["waiting", "running", "asking", "done", "failed", "stopped"]
    threadId: str
    runId: str | None               # the request in Ask that began it
    doing: str
    steps: list[WorkStep]
    notes: list[str]                # quick updates in sentences, the oldest first
    reason: str | None              # why it failed, for the person
    createdAt: str
    startedAt: str | None
    endedAt: str | None
    ms: int | None
    pages: list[PageCard]


class WorkList(BaseModel):
    items: list[Work]


class Stopped(BaseModel):
    ok: bool


class Pin(BaseModel):
    pinned: bool


def _store(request: Request) -> s.Store:
    return s.Store.for_app(request.app)


async def _shown(store: s.Store, works: list[s.Work]) -> list[dict]:
    pages = await store.of_works([w.id for w in works])
    return [s.shown(w, pages.get(w.id, [])) for w in works]


async def _one(request: Request, work: uuid.UUID) -> dict:
    w = await _store(request).get(str(work))
    if w is None:
        raise NotFoundError("there is no work with that id")
    return (await _shown(_store(request), [w]))[0]


@router.get("/works", response_model=WorkList)
async def works(request: Request, thread: uuid.UUID | None = None) -> dict:
    return {"items": await _shown(_store(request), await _store(request).of(str(thread) if thread else None))}


@router.get("/works/{work}", response_model=Work)
async def one_work(request: Request, work: uuid.UUID) -> dict:
    return await _one(request, work)


@router.post("/works/{work}/stop", response_model=Stopped, dependencies=_CHANGES)
async def stop(request: Request, work: uuid.UUID) -> Stopped:
    return Stopped(ok=await Lane.of(request.app).stop(str(work)))


@router.post("/works/{work}/again", response_model=Work, dependencies=_CHANGES)
async def again(request: Request, work: uuid.UUID) -> dict:
    await _one(request, work)
    if not await Lane.of(request.app).again(str(work)):
        raise ConflictError("this work goes on or is done")
    return await _one(request, work)


@router.delete("/works/{work}", status_code=204, dependencies=_CHANGES)
async def forget_work(request: Request, work: uuid.UUID) -> Response:
    if not await _store(request).drop(str(work)):
        raise ConflictError("this work goes on, or is not there")
    return Response(status_code=204)


@router.get("/pages", response_model=PageList)
async def pages(request: Request, query: Annotated[str, Query(max_length=200)] = "") -> dict:
    return {"items": await _store(request).pages(query)}


async def _page(request: Request, page: uuid.UUID) -> dict:
    found = await _store(request).page(str(page))
    if found is None:
        raise NotFoundError("there is no page with that id")
    return found


@router.get("/pages/{page}", response_model=Page)
async def one_page(request: Request, page: uuid.UUID) -> dict:
    p = await _page(request, page)
    return s.card(p) | {"blocks": p["blocks"], "sources": p["sources"], "checks": p["checks"], "related": await _store(request).cards(p["related"])}


@router.get("/pages/{page}/markdown", response_class=PlainTextResponse)
async def as_text(request: Request, page: uuid.UUID) -> PlainTextResponse:
    return PlainTextResponse(blocks.markdown(await _page(request, page)), media_type="text/markdown")


@router.put("/pages/{page}/pin", status_code=204, dependencies=_CHANGES)
async def pin(request: Request, page: uuid.UUID, body: Pin) -> Response:
    if not await _store(request).pin(str(page), body.pinned):
        raise NotFoundError("there is no page with that id")
    return Response(status_code=204)


@router.delete("/pages/{page}", status_code=204, dependencies=_CHANGES)
async def remove(request: Request, page: uuid.UUID) -> Response:
    if not await _store(request).remove(str(page)):
        raise NotFoundError("there is no page with that id")
    return Response(status_code=204)
