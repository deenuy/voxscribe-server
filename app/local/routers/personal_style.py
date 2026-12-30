"""How Vox speaks with the person (VOX-PSN, app/local/personal_style/). Personal product only.

    GET    /v1/personal-style           the two texts and the choices
    PUT    /v1/personal-style           all of it. The next answer has it, and the next spoken conversation
    DELETE /v1/personal-style           Vox as it is. The texts are gone
    GET    /v1/personal-style/avatar    the character that Vox wears, its colour, and whether the choice is switched on
    PUT    /v1/personal-style/avatar    another one. Every open window is told (avatar.changed)
    POST   /v1/personal-style/preview   one answer with a draft of it. Nothing is kept: no question, no answer, no draft
"""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.local import about_me
from app.local.ask import talk, warm
from app.local.ask.models import Models
from app.local.memory_store import profile
from app.local.personal_style import store as style_store
from app.local.personal_style.store import Styles, told
from app.local.personal_style.words import MOST_CHARS, Style
from app.local.routers._control import may_change, personal_only
from app.local.voice.adapters.gate_policy import passes

router = APIRouter(prefix="/v1/personal-style", tags=["personal-style"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
_Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=MOST_CHARS)]
Step = Annotated[int, Field(ge=0, le=2)]        # 1: as Vox is


class PersonalStyle(BaseModel):
    about: _Text = ""
    manner: _Text = ""
    style: Literal["", "companion", "advisor", "assistant", "mentor", "research", "professor"] = ""
    warmth: Step = 1
    directness: Step = 1
    depth: Step = 1
    length: Step = 1
    voice_short: bool = Field(True, alias="voiceShort")
    listen_first: bool = Field(True, alias="listenFirst")
    greetings: Literal["off", "light", "warm"] = "off"          # VOX-PSN-007: the opener, and the closer with Warm
    use_name: bool = Field(True, alias="useName")
    preferred_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] = Field("", alias="preferredName")
    speak_while_working: bool = Field(False, alias="speakWhileWorking")     # voice only (VOX-PSN-008)
    relationship: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None = None      # what they are to Vox (VOX-PSN-010). None, as an older app sends it: it stays as it is
    teasing: Literal["off", "light", "cheeky"] | None = None
    model_config = {"populate_by_name": True}


class PersonalStyleOut(PersonalStyle):
    available: bool = False         # read only: the engine has the opener and the closer switched on (VOXSCRIBE_WARMTH), in the personal product


class Preview(BaseModel):
    style: PersonalStyle
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
    voice: bool = False                 # as it is told in a spoken conversation


class Previewed(BaseModel):
    answer: str
    opener: str = ""                # what the draft says before the work, and after the answer with Warm; empty when greetings are off or unavailable
    closer: str = ""


_Id = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,31}$")]        # the app has the lists, and shows Classic and "match" for one it does not know


class Avatar(BaseModel):
    avatar: _Id
    colour: _Id | None = None       # "match": the colour of the chosen agent. None: it stays as it is


class AvatarOut(BaseModel):
    avatar: str
    colour: str
    available: bool                 # the engine has the choice switched on (VOXSCRIBE_AVATARS), in the personal product


def _out(s: Style, available: bool) -> PersonalStyleOut:
    return PersonalStyleOut(**{f: getattr(s, f) for f in PersonalStyle.model_fields}, available=available)


@router.get("", response_model=PersonalStyleOut)
async def read(request: Request) -> PersonalStyleOut:
    return _out(await Styles.for_app(request.app).read(), style_store.switched_on(request.app))


@router.put("", response_model=PersonalStyleOut, dependencies=_CHANGES)
async def save(request: Request, body: PersonalStyle) -> PersonalStyleOut:
    sent = body.model_dump()
    if None in sent.values():
        held = await Styles.for_app(request.app).read()
        sent = {k: getattr(held, k) if v is None else v for k, v in sent.items()}
    saved = await Styles.for_app(request.app).save(Style(**sent))
    about_me.changed()
    profile.stale()                 # the name and what they wrote about themselves are in the profile that is held ready
    return _out(saved, style_store.switched_on(request.app))


@router.delete("", status_code=204, dependencies=_CHANGES)
async def clear(request: Request) -> Response:
    await Styles.for_app(request.app).clear()
    return Response(status_code=204)


@router.get("/avatar", response_model=AvatarOut)
async def avatar(request: Request) -> AvatarOut:
    on = style_store.avatars_on(request.app)
    worn, colour = await Styles.for_app(request.app).worn() if on else (style_store.CLASSIC, style_store.MATCH)
    return AvatarOut(avatar=worn, colour=colour, available=on)


@router.put("/avatar", response_model=AvatarOut, dependencies=_CHANGES)
async def wear(request: Request, body: Avatar) -> AvatarOut:
    if not style_store.avatars_on(request.app):
        raise HTTPException(status_code=404, detail="Avatars are not switched on.")
    worn, colour = await Styles.for_app(request.app).wear(body.avatar, body.colour)
    about_me.changed()              # who Vox is has its looks in it (companion/selfcard.py): the next reply knows the new ones
    profile.stale()
    return AvatarOut(avatar=worn, colour=colour, available=True)


@router.post("/preview", response_model=Previewed)
async def preview(request: Request, body: Preview) -> Previewed:
    models = Models(request.app)
    models.manner = f"\n\n{words}" if (words := await told(request.app, voice=body.voice, draft=Style(**body.style.model_dump(exclude_none=True)))) else ""
    answer, _ = await talk.write(models, body.text, "", "", lambda _w: None, lambda line: passes(request.app, line))
    opener, closer = await warm.preview(request.app, Style(**body.style.model_dump(exclude_none=True)))
    return Previewed(answer=answer, opener=opener, closer=closer)
