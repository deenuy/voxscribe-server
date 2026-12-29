"""Skills (VOX-SKL, app/local/ask/skills/). Personal product only.

    GET    /v1/skills               those that come with VoxScribe, then the person's own
    GET    /v1/skills/{name}        one, with its text
    POST   /v1/skills               a new one of the person's own, as text
    PUT    /v1/skills/{name}        another text for one of their own. Its name follows its title
    PUT    /v1/skills/{name}/active on or off
    DELETE /v1/skills/{name}        one of their own, for good, with its versions
    POST   /v1/skills/import        a Markdown file or a zip with a SKILL.md, as the body. Its name comes in `X-File-Name`, percent-encoded. It is off until it is turned on
    GET    /v1/skills/{name}/versions                    every text that was saved, the newest first
    GET    /v1/skills/{name}/versions/{number}           one of them, with the texts that came along
    POST   /v1/skills/{name}/versions/{number}/restore   used again, as a new version

One is used by words only, in Ask. A text that cannot be done is refused with what to change.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, Path, Request, Response
from pydantic import BaseModel, Field

from app.local.ask.skills import bundle
from app.local.ask.skills.format import MOST_CHARS, SkillFault
from app.local.ask.skills.store import Kept, Skills
from app.local.errors import InvalidRequestError, NotFoundError
from app.local.kept_files import shown_name
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/skills", tags=["skills"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
Name = Annotated[str, Path(pattern=r"^[a-z0-9-]{1,64}$")]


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
    origin: Literal["written", "imported"]
    guide: bool                     # one of the open standard: its parts are worked out for each request, and `sections` is empty
    version: int


class SkillDetail(SkillCard):
    text: str
    file: str | None                # the file it was brought in with
    notes: list[str]                # what the person should know of one that was brought in


class SkillVersion(BaseModel):
    number: int
    createdAt: datetime
    files: list[str]


class SkillVersions(BaseModel):
    items: list[SkillVersion]


class SkillFile(BaseModel):
    path: str
    text: str


class SkillVersionDetail(BaseModel):
    number: int
    text: str
    files: list[SkillFile]


class SkillList(BaseModel):
    items: list[SkillCard]


class SkillText(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=MOST_CHARS)]


class SkillActive(BaseModel):
    active: bool


def _card(k: Kept) -> dict:
    s = k.skill
    return {"name": s.name, "title": s.title, "description": s.description, "when": list(s.when), "asks": s.asks, "research": s.research, "prototype": s.prototype, "minutes": s.minutes,
            "sections": list(dict.fromkeys(p.section for p in s.parts)), "own": k.own, "active": k.active, "text": k.text,
            "origin": k.origin, "guide": bool(s.guide), "version": k.version, "file": k.file, "notes": list(k.notes)}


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


@router.post("/import", response_model=SkillDetail, status_code=201, dependencies=_CHANGES)
async def import_skill(request: Request, x_file_name: str = Header("", max_length=2000)) -> dict:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > bundle.MOST_BYTES:
            break
    name = shown_name(unquote(x_file_name))
    try:
        found = bundle.read(name, bytes(data))
        return _card(await Skills.for_app(request.app).put(found.text, files=found.files, file=name, notes=tuple(found.notes)))
    except SkillFault as exc:
        raise InvalidRequestError(str(exc)) from None


@router.get("/{name}/versions", response_model=SkillVersions)
async def versions(request: Request, name: Name) -> dict:
    await _one(request, name)
    return {"items": [{"number": v["number"], "createdAt": v["created_at"], "files": v["files"]} for v in await Skills.for_app(request.app).versions(name)]}


@router.get("/{name}/versions/{number}", response_model=SkillVersionDetail)
async def one_version(request: Request, name: Name, number: int) -> dict:
    if (v := await Skills.for_app(request.app).version(name, number)) is None:
        raise NotFoundError("there is no such version of this skill")
    return {"number": v["number"], "text": v["body"], "files": v["files"]}


@router.post("/{name}/versions/{number}/restore", response_model=SkillDetail, dependencies=_CHANGES)
async def restore(request: Request, name: Name, number: int) -> dict:
    try:
        kept = await Skills.for_app(request.app).back_to(name, number)
    except SkillFault as exc:
        raise InvalidRequestError(str(exc)) from None
    if kept is None:
        raise NotFoundError("there is no such version of this skill")
    return _card(kept)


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
