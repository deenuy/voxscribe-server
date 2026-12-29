"""Skills (VOX-SKL, app/local/ask/skills/). Personal product only.

    GET    /v1/skills               those that come with VoxScribe, then the person's own
    GET    /v1/skills/{name}        one, with its text
    POST   /v1/skills               a new one of the person's own, as text
    PUT    /v1/skills/{name}        another text for one of their own. Its name follows its title
    PUT    /v1/skills/{name}/active on or off
    DELETE /v1/skills/{name}        one of their own, for good

One is used by words only, in Ask. A text that cannot be done is refused with what to change.
"""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, Field

from app.local.ask.skills.format import MOST_CHARS, SkillFault
from app.local.ask.skills.store import Kept, Skills
from app.local.errors import InvalidRequestError, NotFoundError
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/skills", tags=["skills"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
Name = Annotated[str, Path(pattern=r"^[a-z0-9-]{1,60}$")]


class SkillCard(BaseModel):
    name: str
    title: str
    description: str
    when: list[str]                 # words of a request that ask for it
    asks: str                       # what it says when it is named with nothing to work on
    research: Literal["product", "company", "topic", "none"]
    prototype: bool
    minutes: int
    sections: list[str]             # of the page that it makes
    own: bool                       # of the person, who may change and delete it
    active: bool


class SkillDetail(SkillCard):
    text: str


class SkillList(BaseModel):
    items: list[SkillCard]


class SkillText(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=MOST_CHARS)]


class SkillActive(BaseModel):
    active: bool


def _card(k: Kept) -> dict:
    s = k.skill
    return {"name": s.name, "title": s.title, "description": s.description, "when": list(s.when), "asks": s.asks, "research": s.research, "prototype": s.prototype, "minutes": s.minutes,
            "sections": list(dict.fromkeys(p.section for p in s.parts)), "own": k.own, "active": k.active, "text": k.text}


async def _one(request: Request, name: str) -> Kept:
    kept = await Skills.for_app(request.app).get(name)
    if kept is None:
        raise NotFoundError("there is no skill with that name")
    return kept


@router.get("", response_model=SkillList)
async def list_skills(request: Request) -> dict:
    return {"items": [_card(k) for k in await Skills.for_app(request.app).all()]}


@router.get("/{name}", response_model=SkillDetail)
async def one_skill(request: Request, name: Name) -> dict:
    return _card(await _one(request, name))


@router.post("", response_model=SkillDetail, status_code=201, dependencies=_CHANGES)
async def new_skill(request: Request, body: SkillText) -> dict:
    try:
        return _card(await Skills.for_app(request.app).put(body.text))
    except SkillFault as exc:
        raise InvalidRequestError(str(exc)) from None


@router.put("/{name}", response_model=SkillDetail, dependencies=_CHANGES)
async def change_skill(request: Request, name: Name, body: SkillText) -> dict:
    if not (await _one(request, name)).own:
        raise InvalidRequestError("This one comes with VoxScribe and cannot be changed. Make a copy under another title.")
    try:
        return _card(await Skills.for_app(request.app).put(body.text, instead_of=name))
    except SkillFault as exc:
        raise InvalidRequestError(str(exc)) from None


@router.put("/{name}/active", response_model=SkillDetail, dependencies=_CHANGES)
async def turn_skill(request: Request, name: Name, body: SkillActive) -> dict:
    await _one(request, name)
    await Skills.for_app(request.app).turn(name, body.active)
    return _card(await _one(request, name))


@router.delete("/{name}", status_code=204, dependencies=_CHANGES)
async def remove_skill(request: Request, name: Name) -> Response:
    if not await Skills.for_app(request.app).remove(name):
        raise NotFoundError("there is no skill of yours with that name")
    return Response(status_code=204)
