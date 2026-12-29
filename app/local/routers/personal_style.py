"""How Vox speaks with the person (VOX-PSN, app/local/personal_style/). Personal product only.

    GET    /v1/personal-style           the two texts and the choices
    PUT    /v1/personal-style           all of it. The next answer has it, and the next spoken conversation
    DELETE /v1/personal-style           Vox as it is. The texts are gone
    POST   /v1/personal-style/preview   one answer with a draft of it. Nothing is kept: no question, no answer, no draft
"""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.local.ask import talk
from app.local.ask.models import Models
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
    model_config = {"populate_by_name": True}


class Preview(BaseModel):
    style: PersonalStyle
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
    voice: bool = False                 # as it is told in a spoken conversation


class Previewed(BaseModel):
    answer: str


def _out(s: Style) -> PersonalStyle:
    return PersonalStyle(**{f: getattr(s, f) for f in PersonalStyle.model_fields})


@router.get("", response_model=PersonalStyle)
async def read(request: Request) -> PersonalStyle:
    return _out(await Styles.for_app(request.app).read())


@router.put("", response_model=PersonalStyle, dependencies=_CHANGES)
async def save(request: Request, body: PersonalStyle) -> PersonalStyle:
    return _out(await Styles.for_app(request.app).save(Style(**body.model_dump())))


@router.delete("", status_code=204, dependencies=_CHANGES)
async def clear(request: Request) -> Response:
    await Styles.for_app(request.app).clear()
    return Response(status_code=204)


@router.post("/preview", response_model=Previewed)
async def preview(request: Request, body: Preview) -> Previewed:
    models = Models(request.app)
    models.manner = f"\n\n{words}" if (words := await told(request.app, voice=body.voice, draft=Style(**body.style.model_dump()))) else ""
    answer, _ = await talk.write(models, body.text, "", "", lambda _w: None, lambda line: passes(request.app, line))
    return Previewed(answer=answer)
