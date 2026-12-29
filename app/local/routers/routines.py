"""Work that comes back (VOX-GOL-005, app/local/ask/routines/). Personal product only.

    GET    /v1/routines             the active ones, then the paused
    GET    /v1/routines/{id}        one, with what came of each time
    PATCH  /v1/routines/{id}        on or off, its name, what it looks for, the words that leave, when
    DELETE /v1/routines/{id}        gone with its history. What it put into conversations stays

One is begun by words only, in Ask, because it is read back first and needs a yes. To run one now, ask for it in its conversation.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.local.ask import web
from app.local.ask.routines import service, words
from app.local.ask.routines import store as s
from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.routers._control import may_change, personal_only
from app.local.tools import web_search

router = APIRouter(prefix="/v1/routines", tags=["routines"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
_Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]


class RoutineRun(BaseModel):
    number: int
    dueAt: datetime
    startedAt: datetime
    endedAt: datetime | None        # null: under way, or cut off
    outcome: Literal["new", "nothing_new", "failed", "network_off"] | None
    found: int                      # pages that were not seen before
    shown: int
    runId: str | None               # its answer in Ask


class Routine(BaseModel):
    id: str
    title: str
    task: str
    searches: list[str]             # exactly the words that leave this machine
    sentTo: str
    about: str                      # what the person said about themselves for it. It stays on the engine's computer
    days: list[int]                 # 1 Monday to 7 Sunday
    time: str                       # HH:MM in `zone`
    when: str
    zone: str
    active: bool
    nextAt: datetime | None
    threadId: str
    createdAt: datetime
    lastOutcome: Literal["new", "nothing_new", "failed", "network_off"] | None = None
    lastAt: datetime | None = None


class RoutineDetail(Routine):
    runs: list[RoutineRun]


class RoutineList(BaseModel):
    items: list[Routine]
    most: int = s.MOST              # active at a time


class RoutineChange(BaseModel):
    active: bool | None = None
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)] | None = None
    task: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=400)] | None = None
    searches: list[_Line] | None = Field(None, min_length=1, max_length=3)
    about: str | None = Field(None, max_length=2000)
    days: list[Annotated[int, Field(ge=1, le=7)]] | None = Field(None, min_length=1, max_length=7)
    time: str | None = Field(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


def _out(r: s.Routine, runs: list[dict]) -> dict:
    last = next((x for x in runs if x["outcome"]), None)
    return {"id": r.id, "title": r.title, "task": r.task, "searches": list(r.searches), "sentTo": web_search.SENT_TO,
            "about": r.about, "days": sorted(r.days), "time": f"{r.at_minute // 60:02d}:{r.at_minute % 60:02d}", "when": str(words.When(r.days, r.at_minute)), "zone": r.zone,
            "active": r.state == s.ACTIVE, "nextAt": r.next_at, "threadId": r.thread_id, "createdAt": r.created_at,
            "lastOutcome": last["outcome"] if last else None, "lastAt": last["ended_at"] if last else None,
            "runs": [{"number": x["number"], "dueAt": x["due_at"], "startedAt": x["started_at"], "endedAt": x["ended_at"], "outcome": x["outcome"], "found": x["found"],
                      "shown": x["shown"], "runId": x["ask_run_id"]} for x in runs]}


async def _one(request: Request, routine: str) -> RoutineDetail:
    store = s.Store.for_app(request.app)
    r = await store.get(routine)
    if r is None:
        raise NotFoundError("there is no routine with that id")
    return RoutineDetail.model_validate(_out(r, await store.history(r.id)))


@router.get("", response_model=RoutineList)
async def list_routines(request: Request) -> RoutineList:
    store = s.Store.for_app(request.app)
    return RoutineList.model_validate({"items": [_out(r, await store.history(r.id)) for r in await store.all()]})


@router.get("/{routine}", response_model=RoutineDetail)
async def one_routine(request: Request, routine: uuid.UUID) -> RoutineDetail:
    return await _one(request, str(routine))


@router.patch("/{routine}", response_model=RoutineDetail, dependencies=_CHANGES)
async def change_routine(request: Request, routine: uuid.UUID, body: RoutineChange) -> RoutineDetail:
    values = body.model_dump(exclude_none=True, exclude={"active", "time", "days", "searches"})
    if body.time is not None:
        values["at_minute"] = int(body.time[:2]) * 60 + int(body.time[3:])
    if body.days is not None:
        values["days"] = tuple(sorted(set(body.days)))
    if body.searches is not None:
        names = await web.names_of(request.app)
        values["searches"] = tuple(x for x in (web.clean(said, names) for said in body.searches) if x)
        if not values["searches"]:
            raise InvalidRequestError("words to search for are needed")
    if (title := values.get("title")) is not None and (same := await s.Store.for_app(request.app).named(title)) is not None and same.id != str(routine):
        raise ConflictError("another routine has this name")
    changed = await service.change(request.app, str(routine), active=body.active, **values)
    if changed is None:
        raise NotFoundError("there is no routine with that id")
    if changed == service.FULL:
        raise ConflictError(f"at most {s.MOST} routines can be active")
    return await _one(request, str(routine))


@router.delete("/{routine}", status_code=204, dependencies=_CHANGES)
async def delete_routine(request: Request, routine: uuid.UUID) -> Response:
    """Idempotent."""
    await service.remove(request.app, str(routine))
    return Response(status_code=204)
