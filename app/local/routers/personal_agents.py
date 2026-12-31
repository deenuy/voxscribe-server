"""Personal agents (VOX-PAG, app/local/ask/personal/). Personal product only.

    GET    /v1/personal-agents                the person's, in their order. The ready-made ones are there from the first time on
    GET    /v1/personal-agents/presets        the ready-made ones
    GET    /v1/personal-agents/activity       what each did in the last `days`
    GET    /v1/personal-agents/{id}
    POST   /v1/personal-agents                a new one
    PUT    /v1/personal-agents/{id}           all of it
    DELETE /v1/personal-agents/{id}           its chats stay, and are Vox's then

A chat is begun with one by `agentId` in POST /v1/ask. /v1/agents is something else: the team that works behind all of them.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.local.ask.personal import store as s
from app.local.ask.skills.store import Skills
from app.local.errors import InvalidRequestError, NotFoundError
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/personal-agents", tags=["personal-agents"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
Shape = Literal["circle", "pebble", "leaf", "drop", "cloud", "hexagon", "tile", "shield"]
Colour = Literal["blue", "teal", "green", "yellow", "orange", "red", "pink", "violet", "brown", "grey"]
_Line = Annotated[str, StringConstraints(strip_whitespace=False, min_length=2, max_length=160)]


class AgentText(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40)]
    purpose: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=200)]
    shape: Shape = "circle"
    colour: Colour = "blue"
    avatar: Annotated[str, Field(pattern=r"^[a-z0-9-]{0,40}$")] | None = None        # an avatar of the app instead of the shape; empty: the shape. Left out in a change: as it was
    manner: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1_500)] = ""
    skills: list[Annotated[str, Field(pattern=r"^[a-z0-9-]{1,64}$")]] = Field([], max_length=12)
    leads: bool = False                 # a new chat begins with the first of its skills by itself
    places: list[Annotated[str, Field(max_length=80)]] = Field([], max_length=30)       # ids of GET /v1/ask; empty: everything that is connected
    starters: list[_Line] = Field([], max_length=6)


class PersonalAgent(AgentText):
    id: str
    preset: str | None


class PersonalAgents(BaseModel):
    items: list[PersonalAgent]


class Preset(AgentText):
    preset: str


class Presets(BaseModel):
    items: list[Preset]


class Activity(BaseModel):
    chats: int
    answers: int
    unanswered: int                     # nothing was found, or it was refused
    good: int
    bad: int
    medianMs: int | None
    lastAt: datetime | None
    pages: int
    working: int                        # long work that goes on now
    workDone: int
    workFailed: int
    routines: int                       # that are active in its chats


class Activities(BaseModel):
    days: int
    agents: dict[str, Activity]


def _shown(a: s.Agent) -> dict:
    return {k: list(v) if isinstance(v, tuple) else v for k, v in vars(a).items() if k != "position"}


async def _from(request: Request, body: AgentText) -> s.Agent:
    known = {k.skill.name for k in await Skills.for_app(request.app).all()}
    if unknown := [x for x in body.skills if x not in known]:
        raise InvalidRequestError(f"there is no skill {unknown[0]}")
    if body.leads and not body.skills:
        raise InvalidRequestError("an agent that begins with a skill needs one")
    return s.Agent(id="", **{k: tuple(dict.fromkeys(v)) if isinstance(v, list) else v.replace("\x00", "") if isinstance(v, str) else v for k, v in body.model_dump().items()})


async def _one(request: Request, agent: uuid.UUID) -> s.Agent:
    found = await s.Agents.for_app(request.app).get(str(agent))
    if found is None:
        raise NotFoundError("there is no agent with that id")
    return found


@router.get("", response_model=PersonalAgents)
async def all_agents(request: Request) -> dict:
    return {"items": [_shown(a) for a in await s.Agents.for_app(request.app).all()]}


@router.get("/presets", response_model=Presets)
async def presets() -> dict:
    return {"items": [_shown(a) for a, _ in s.presets().values()]}


@router.get("/activity", response_model=Activities)
async def activity(request: Request, days: Annotated[int, Query(ge=1, le=90)] = 7) -> dict:
    return {"days": days, "agents": await s.Agents.for_app(request.app).activity(days)}


@router.get("/{agent}", response_model=PersonalAgent)
async def one_agent(request: Request, agent: uuid.UUID) -> dict:
    return _shown(await _one(request, agent))


@router.post("", response_model=PersonalAgent, status_code=201, dependencies=_CHANGES)
async def new_agent(request: Request, body: AgentText) -> dict:
    return _shown(await s.Agents.for_app(request.app).add(await _from(request, body)))


@router.put("/{agent}", response_model=PersonalAgent, dependencies=_CHANGES)
async def change_agent(request: Request, agent: uuid.UUID, body: AgentText) -> dict:
    await _one(request, agent)
    return _shown(await s.Agents.for_app(request.app).change(str(agent), await _from(request, body)))


@router.delete("/{agent}", status_code=204, dependencies=_CHANGES)
async def remove_agent(request: Request, agent: uuid.UUID) -> Response:
    if not await s.Agents.for_app(request.app).remove(str(agent)):
        raise NotFoundError("there is no agent with that id")
    return Response(status_code=204)
