"""Career Scout (app/local/ask/scout/, docs/career-scout.md): what it learned, whose a routine is, and its work. Personal product only, behind a
switch (VOXSCRIBE_SCOUT_AGENT_ENABLED): with it off every route but the first answers 409.

    GET    /v1/scout                          its page: the profile and its versions, sources, companies, its worker and its last work
    PUT    /v1/scout/profile                  the profile as the person wrote it. `base`: the version it was changed from. 409 when there is a newer one
    POST   /v1/scout/profile/rollback         a version from before, as the newest one
    POST   /v1/scout/feedback                 save, skip, applied or more_like_this, of a find by its key
    PUT    /v1/scout/routines/{id}            {"owned": true}: from its next time on the agent does this routine. false: Vox does, as before
    POST   /v1/scout/routines/{id}/shadow     the agent looks as if it were the last time. Told to nobody, and nothing counts as seen
    GET    /v1/scout/tasks/{id}               a piece of its work, with its result and the words of the page behind each fact
    POST   /v1/scout/tasks/{id}/cancel        stop it

A chat with the agent is a question of Ask with its `agentId`.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from app.local.ask import scout
from app.local.ask.scout import ID, judge, learning, service
from app.local.ask.scout import profile as p
from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.harness import tasks as t
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/scout", tags=["scout"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
OFF = "Career Scout is switched off on this engine"
_Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=60)]
_Terms = Annotated[list[_Term], Field(max_length=p.MOST_EACH)]


class Targets(BaseModel):
    roles: _Terms = []
    fields: _Terms = []
    places: _Terms = []
    likes: _Terms = []


class ProfileEdit(BaseModel):
    base: int = Field(ge=0)                 # the version that was changed
    targets: Targets
    mustHaves: _Terms = []
    dealbreakers: _Terms = []
    weights: dict[str, Annotated[float, Field(ge=p.LEAST, le=p.MOST)]] = {}


class CareerProfile(BaseModel):
    version: int
    targets: Targets
    mustHaves: list[str]
    dealbreakers: list[str]
    weights: dict[str, float]               # a factor on the usual weight, for what is not usual
    source: Literal["begun", "said", "edited", "learned", "rolled_back"]
    why: str
    createdAt: datetime


class Weight(BaseModel):
    id: str
    name: str                               # what it is, in words
    usual: float


class SourceStat(BaseModel):
    source: str
    found: int
    kept: int
    saved: int


class Company(BaseModel):
    company: str
    ats: str
    boardUrl: str
    saved: bool
    lastChecked: datetime | None
    brought: int                            # how many of its roles were told


class ScoutTask(BaseModel):
    id: str
    goal: str
    state: Literal["queued", "working", "done", "failed", "cancelled", "withdrawn"]
    status: Literal["ok", "partial", "empty", "failed", "needs_input"] | None
    step: str
    at: int | None = None                   # the step it is at, of `of`
    of: int | None = None
    shadow: bool
    profileVersion: int | None
    specVersion: int
    attempts: int
    error: str | None
    createdAt: datetime
    startedAt: datetime | None
    endedAt: datetime | None


class ScoutItem(BaseModel):
    key: str
    title: str
    url: str
    fields: dict[str, str]
    quotes: dict[str, str] = {}             # fact -> the words of the page behind it
    features: dict[str, float] = {}
    score: float = 0


class ScoutTaskDetail(ScoutTask):
    summary: str = ""
    voiceLine: str = ""
    items: list[ScoutItem] = []
    counts: dict[str, int] = {}
    against: int | None = None              # of a time in the shadow: the number of the routine's time that it stands beside


class ScoutPage(BaseModel):
    on: bool
    agentId: str | None = None
    routineIds: list[str] = []              # that it looks after
    workerHere: bool = False
    workerVersion: str | None = None
    profile: CareerProfile | None = None
    versions: list[CareerProfile] = []      # the newest first, the present one among them
    weights: list[Weight] = []              # what can count more or less
    waitingSignals: int = 0                 # saves and skips that led to no change yet
    neededSignals: int = learning.NEEDED
    sources: list[SourceStat] = []
    companies: list[Company] = []
    tasks: list[ScoutTask] = []


class Rollback(BaseModel):
    version: int = Field(ge=1)


class Feedback(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    signal: Literal["save", "skip", "applied", "more_like_this"]
    reason: str = Field("", max_length=200)


class Owned(BaseModel):
    owned: bool


class OwnedOut(BaseModel):
    routineId: str
    agentId: str | None
    owned: bool
    threadId: str


def _on(request: Request) -> None:
    if not scout.on(request.app):
        raise ConflictError(OFF)


def _profile(x: p.Profile) -> dict:
    return {"version": x.version, "targets": x.targets, "mustHaves": list(x.must_haves), "dealbreakers": list(x.dealbreakers), "weights": x.weights, "source": x.source, "why": x.why, "createdAt": x.created_at}


def _task(x: t.Task) -> dict:
    return {"id": x.id, "goal": x.goal, "state": x.state, "status": x.status, "step": x.step, "at": x.progress.get("at"), "of": x.progress.get("of"), "shadow": x.shadow, "profileVersion": x.memory_version,
            "specVersion": x.spec_version, "attempts": x.attempts, "error": x.error, "createdAt": x.created_at, "startedAt": x.started_at, "endedAt": x.ended_at}


def _detail(x: t.Task) -> dict:
    result: dict[str, Any] = x.result or {}
    return {**_task(x), "summary": result.get("summary", ""), "voiceLine": result.get("voice_line", ""), "items": result.get("items", []), "against": x.inputs.get("against"),
            "counts": {k: v for k, v in ((result.get("more") or {}).get("counts") or {}).items() if isinstance(v, int)}}


def _kept(made: p.Profile | None) -> dict:
    if made is None:
        raise ConflictError("it was changed meanwhile: read it again")
    return _profile(made)


@router.get("", response_model=ScoutPage)
async def page(request: Request) -> dict:
    if not scout.on(request.app):
        return {"on": False}
    x = await service.told(request.app)
    versions = [_profile(v) for v in x["profiles"]]
    return {"on": True, "agentId": x["agent"].id if x["agent"] else None, "routineIds": [r.id for r in x["routines"]], "workerHere": bool(x["worker"] and x["worker"]["here"]),
            "workerVersion": x["worker"]["version"] if x["worker"] else None, "profile": versions[0] if versions else None, "versions": versions,
            "weights": [{"id": k, "name": judge.NAMES[k], "usual": v} for k, v in judge.USUAL.items()], "waitingSignals": x["signals"], "sources": x["sources"],
            "companies": [{"company": c["company"], "ats": c["ats"], "boardUrl": c["board_url"], "saved": c["notes"] == "saved", "lastChecked": c["last_checked"], "brought": c["brought"]} for c in x["companies"]],
            "tasks": [_task(v) for v in x["tasks"]]}


@router.put("/profile", response_model=CareerProfile, dependencies=[*_CHANGES, Depends(_on)])
async def edit(request: Request, body: ProfileEdit) -> dict:
    if unknown := [k for k in body.weights if k not in judge.USUAL]:
        raise InvalidRequestError(f"there is no weight {unknown[0]}")
    return _kept(await p.Profiles.for_app(request.app).edit(body.base, body.targets.model_dump(), body.mustHaves, body.dealbreakers, body.weights))


@router.post("/profile/rollback", response_model=CareerProfile, dependencies=[*_CHANGES, Depends(_on)])
async def rollback(request: Request, body: Rollback) -> dict:
    profiles = p.Profiles.for_app(request.app)
    if await profiles.version(body.version) is None:
        raise NotFoundError("there is no such version")
    return _kept(await profiles.back_to(body.version))


@router.post("/feedback", response_model=CareerProfile | None, dependencies=[*_CHANGES, Depends(_on)])
async def feedback(request: Request, body: Feedback) -> dict | None:
    """The profile as it stands after it, which is a new version when enough signals agree."""
    if not await learning.record(request.app, body.key, body.signal, body.reason):
        raise NotFoundError("there is no such find")
    now = await p.Profiles.for_app(request.app).now()
    return _profile(now) if now else None


@router.put("/routines/{routine}", response_model=OwnedOut, dependencies=[*_CHANGES, Depends(_on)])
async def look_after(request: Request, routine: uuid.UUID, body: Owned) -> dict:
    try:
        r = await service.take(request.app, str(routine), body.owned)
    except ValueError:
        raise ConflictError(service.NOT_IT) from None
    if r is None:
        raise NotFoundError("there is no routine with that id")
    return {"routineId": r.id, "agentId": r.agent_id, "owned": r.owner is not None, "threadId": r.thread_id}


@router.post("/routines/{routine}/shadow", response_model=ScoutTask, status_code=202, dependencies=[*_CHANGES, Depends(_on)])
async def shadow(request: Request, routine: uuid.UUID) -> dict:
    made = await service.shadow(request.app, str(routine))
    if made is None:
        raise NotFoundError("there is no routine with that id")
    return _task(made)


async def _one(request: Request, task: uuid.UUID) -> t.Task:
    x = await t.Tasks.for_app(request.app).get(str(task))
    if x is None or x.agent != ID:
        raise NotFoundError("there is no such piece of work")
    return x


@router.get("/tasks/{task}", response_model=ScoutTaskDetail, dependencies=[Depends(_on)])
async def one_task(request: Request, task: uuid.UUID) -> dict:
    return _detail(await _one(request, task))


@router.post("/tasks/{task}/cancel", response_model=ScoutTask, dependencies=[*_CHANGES, Depends(_on)])
async def cancel(request: Request, task: uuid.UUID) -> dict:
    x = await _one(request, task)
    await t.Tasks.for_app(request.app).cancel(x.id)
    return _task(await _one(request, task))
