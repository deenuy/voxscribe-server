"""Moods: how Vox speaks follows the person's day (app/local/moods/, VOX-PSN-009).

    GET    /v1/moods                    everything the screen shows: the settings, both timetables, the moods, what holds now, and what is suggested
    PUT    /v1/moods/settings           only what is sent is changed: the timetable on or off, the timetables, Discreet, and the choices for Charm
    POST   /v1/moods/override           a mood by hand, until its block ends or two hours passed; null: the timetable again
    PUT    /v1/moods/profiles/{id}      change a mood, or make one of the person's own
    DELETE /v1/moods/profiles/{id}      one of the engine's is as in code again; one of the person's is gone
    POST   /v1/moods/{id}/preview       an example line of the mood, and said aloud when a voice client is there

A mood changes how something is said, and nothing else. Personal product only.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.local import events
from app.local.counting import form
from app.local.errors import EngineError
from app.local.moods import profiles as p
from app.local.moods import resolve as r
from app.local.moods import schedule as sch
from app.local.moods import service
from app.local.moods.store import MOST_OWN, Moods
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/moods", tags=["moods"], dependencies=[Depends(personal_only)])

_ID = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
Word = Field(max_length=40)


class BlockIn(BaseModel):
    start: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    mood: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")


class Current(BaseModel):
    mood: str = Field(description="Empty: no mood holds, and Vox is as it always is.")
    name: str
    source: str
    until: datetime | None
    motionScale: float


class MoodsPage(BaseModel):
    on: bool = Field(description="Whether this engine has moods at all (VOXSCRIBE_MOODS).")
    auto: bool
    charm: bool
    charmLevel: str
    charmAloud: bool
    discreet: bool
    current: Current
    weekday: list[dict]
    weekend: list[dict]
    moods: list[dict]
    suggestions: list[str]


class SettingsIn(BaseModel):
    auto: bool | None = None
    charm: bool | None = None
    charmLevel: Literal["subtle", "playful", "bold"] | None = None
    charmAloud: bool | None = None
    discreet: bool | None = None
    weekday: list[BlockIn] | None = Field(None, min_length=1, max_length=sch.MOST_BLOCKS)
    weekend: list[BlockIn] | None = Field(None, min_length=1, max_length=sch.MOST_BLOCKS)


class OverrideIn(BaseModel):
    mood: str | None = Field(None, pattern=r"^[a-z][a-z0-9-]{1,30}$")


class Dials(BaseModel):
    warmth: float | None = Field(None, ge=0, le=1)
    energy: float | None = Field(None, ge=0, le=1)
    formality: float | None = Field(None, ge=0, le=1)
    playfulness: float | None = Field(None, ge=0, le=1)
    flirt: float | None = Field(None, ge=0, le=1)
    verbosity: float | None = Field(None, ge=0, le=1)


class VoiceIn(BaseModel):
    rate: float | None = Field(None, ge=0.85, le=1.15)
    energy: float | None = Field(None, ge=0, le=1)


class AvatarIn(BaseModel):
    motionScale: float | None = Field(None, ge=0.4, le=1.3)


class CheckinIn(BaseModel):
    enabled: bool | None = None
    every: float | None = Field(None, ge=0.5, le=4)
    styles: list[str] | None = Field(None, max_length=7)


class ProfileIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=30)
    persona: str | None = Field(None, min_length=1, max_length=240)
    keywords: list[str] | None = Field(None, max_length=8)
    avoid: list[str] | None = Field(None, max_length=8)
    dials: Dials | None = None
    topicsWelcome: list[str] | None = Field(None, max_length=8)
    topicsAvoid: list[str] | None = Field(None, max_length=8)
    sampleLines: list[str] | None = Field(None, max_length=4)
    voice: VoiceIn | None = None
    avatar: AvatarIn | None = None
    checkin: CheckinIn | None = None
    like: str | None = Field(None, pattern=r"^[a-z][a-z0-9-]{1,30}$", description="For a new mood: the one it is a copy of.")


class Preview(BaseModel):
    text: str
    spoken: bool = Field(description="Whether a voice client was asked to say it.")


def _must_be_on(request: Request) -> None:
    if not service.on(request.app):
        raise EngineError("moods_off", "moods are switched off on this engine", 409)


def _weeks(n: int) -> str:
    return form(n, "time")


async def _page(request: Request) -> MoodsPage:
    app = request.app
    store = Moods.for_app(app)
    moods = await store.profiles()
    settings = await store.settings(set(moods))
    now, local = service.local_now(app)
    standing = r.standing(settings, now, local, set(moods)) if service.on(app) else r.Resolved(None, r.NONE)
    mood = moods.get(standing.mood) if standing.mood else None
    suggested = []
    for weekend, was, became, hour, n in (await store.often() if service.on(app) else []):
        if was in moods and became in moods:
            suggested.append(f"On {'weekends' if weekend else 'weekdays'} around {hour:02d}:00 you changed {moods[was].name} to {moods[became].name} {n} {_weeks(n)} "
                             f"in the last two weeks. You could begin {moods[became].name} earlier there.")
    return MoodsPage(
        on=service.on(app), auto=settings.auto, charm=settings.charm, charmLevel=settings.charm_level, charmAloud=settings.charm_aloud, discreet=settings.discreet,
        current=Current(mood=standing.mood or "", name=mood.name if mood else "", source=standing.source, until=standing.until,
                        motionScale=mood.avatar["motion_scale"] if mood else 1.0),
        weekday=sch.as_json(settings.weekday), weekend=sch.as_json(settings.weekend),
        moods=[p.to_dict(m) | {"allowed": m.id != p.CHARM or settings.charm} for m in moods.values()], suggestions=suggested)


@router.get("", response_model=MoodsPage, summary="The moods, the timetables and what holds now")
async def read_moods(request: Request) -> MoodsPage:
    return await _page(request)


@router.put("/settings", response_model=MoodsPage, summary="Change the settings of the moods", dependencies=[Depends(may_change)])
async def write_settings(request: Request, body: SettingsIn) -> MoodsPage:
    _must_be_on(request)
    store = Moods.for_app(request.app)
    known = set(await store.profiles())
    change: dict = {}
    for name, column in (("auto", "auto"), ("charm", "charm"), ("charmLevel", "charm_level"), ("charmAloud", "charm_aloud"), ("discreet", "discreet")):
        if (value := getattr(body, name)) is not None:
            change[column] = value
    for name in ("weekday", "weekend"):
        if (blocks := getattr(body, name)) is not None:
            cleaned = sch.cleaned([b.model_dump() for b in blocks], known)
            if cleaned is None:
                raise EngineError("invalid_request", "a timetable has one block for a minute, and only moods that exist", 400)
            change[name] = cleaned
    if change.get("charm") is False or change.get("auto") is False or "weekday" in change or "weekend" in change:
        change |= {"override_mood": None, "override_until": None}       # what was chosen by hand ends with the thing it was chosen in
    await store.set(**change)
    await service.load(request.app, fresh=True)
    return await _page(request)


@router.post("/override", response_model=MoodsPage, summary="Choose a mood by hand, or go back to the timetable", dependencies=[Depends(may_change)])
async def override(request: Request, body: OverrideIn) -> MoodsPage:
    _must_be_on(request)
    if await service.choose(request.app, body.mood, "screen") is None:
        raise EngineError("not_found", "there is no such mood, or it is not allowed", 404)
    return await _page(request)


@router.put("/profiles/{mood_id}", response_model=MoodsPage, summary="Change a mood, or make one", dependencies=[Depends(may_change)])
async def write_profile(request: Request, mood_id: str, body: ProfileIn) -> MoodsPage:
    _must_be_on(request)
    if not _ID.match(mood_id):
        raise EngineError("not_found", "there is no such mood", 404)
    store = Moods.for_app(request.app)
    moods = await store.profiles()
    if mood_id not in moods and await store.own_count() >= MOST_OWN:
        raise EngineError("too_many", "there are as many moods of your own as there may be", 409)
    base = moods.get(mood_id) or moods.get(body.like or "") or p.DEFAULTS[p.STEADY]
    if base.id == p.CHARM and mood_id != p.CHARM:
        raise EngineError("invalid_request", "this mood cannot be copied", 400)
    sent = body.model_dump(exclude_none=True, exclude={"like"})
    await store.put_profile(p.from_dict(mood_id, p.to_dict(base) | sent | {"dials": p.to_dict(base)["dials"] | (sent.get("dials") or {})}, base))
    await service.load(request.app, fresh=True)
    return await _page(request)


@router.delete("/profiles/{mood_id}", response_model=MoodsPage, summary="A mood as it came, or one of your own removed", dependencies=[Depends(may_change)])
async def drop_profile(request: Request, mood_id: str) -> MoodsPage:
    _must_be_on(request)
    if not _ID.match(mood_id):
        raise EngineError("not_found", "there is no such mood", 404)
    store = Moods.for_app(request.app)
    settings = await store.settings(set(await store.profiles()))
    if mood_id not in p.DEFAULTS and any(b.mood == mood_id for b in (*settings.weekday, *settings.weekend)):
        raise EngineError("mood_in_use", "a timetable has this mood: take it out there first", 409)
    await store.drop_profile(mood_id)
    await service.load(request.app, fresh=True)
    return await _page(request)


@router.post("/{mood_id}/preview", response_model=Preview, summary="An example line of a mood", dependencies=[Depends(may_change)])
async def preview(request: Request, mood_id: str) -> Preview:
    _must_be_on(request)
    app = request.app
    moods = await Moods.for_app(app).profiles() if _ID.match(mood_id) else {}
    mood = moods.get(mood_id)
    if mood is None:
        raise EngineError("not_found", "there is no such mood", 404)
    held = await service.load(app)
    once = getattr(app.state, "say_once", None)
    if once is None:
        once = app.state.say_once = {}
    turn = len(once) + sum(map(ord, mood_id))
    line = (p.lines_of(mood, held.name if held else "", 1, turn) or [mood.persona])[0]
    said = str(uuid.uuid4())
    while len(once) >= 8:               # asked for and never fetched: no voice client is there
        once.pop(next(iter(once)))
    once[said] = line
    events.publish("notification.line", {"notificationId": said})       # a voice client fetches it once (routers/notifications.py), through the gate
    return Preview(text=line, spoken=True)
