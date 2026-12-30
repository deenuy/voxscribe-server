"""One useful next step at a good moment (VOX-AGT-025, app/local/nudges/).

    GET  /v1/nudges                 what was told and is not answered yet, for the cards on Home
    GET  /v1/nudges/settings        each kind, whether they may be said aloud, and which came lately and why
    PUT  /v1/nudges/settings        a kind on or off, aloud or not
    POST /v1/nudges/sample          one with invented facts, told now the way the real ones are. It counts for no limit and teaches nothing
    POST /v1/nudges/{id}/respond    do, later, dismiss or never. 409 `needs_yes`: this would change a record, so ask the person and send `confirmed`

The event `nudge.changed` carries the identifier, the kind and the state, and no word. Personal product only.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.local.checkins import budget
from app.local.errors import EngineError
from app.local.nudges import answers, schedule, travel, words
from app.local.nudges import store as s
from app.local.places.maps import NAME as GOOGLE_MAPS
from app.local.routers._control import may_change, personal_only
from app.local.routers.checkins import conversation
from app.local.voice.adapters.gate_policy import passes

router = APIRouter(prefix="/v1/nudges", tags=["nudges"], dependencies=[Depends(personal_only)])

Kind = Literal["meeting_soon", "time_to_leave", "conflict", "commitment_due"]
Action = Literal["do", "later", "dismiss", "never"]
LATELY = 15
GO_OVER = {s.MEETING: "What do you want to go over?", s.CONFLICT: "Which one do you want to move? I can only read your calendar, so you change it there."}


class Evidence(BaseModel):
    source: str
    ref: str


class NudgeAction(BaseModel):
    action: Action
    label: str
    needsYes: bool = False


class NudgeView(BaseModel):
    id: str
    kind: Kind
    dedupeKey: str
    priority: int
    reason: str
    evidence: list[Evidence]
    message: str
    actions: list[NudgeAction]
    expiresAt: datetime
    status: str
    deliveredAt: datetime | None
    how: str = Field("", description="voice or card.")
    response: str = ""
    sample: bool = False
    driveMin: int | None = Field(None, description="The drive, while the engine holds it: Google lets nobody keep it.")
    mapsUrl: str | None = None
    attribution: str | None = None


class NudgeList(BaseModel):
    items: list[NudgeView]


class KindView(BaseModel):
    kind: Kind
    name: str
    about: str
    enabled: bool
    often: float = Field(description="1 is always. 0.5 is every second one, after three dismissals in a row.")
    ready: bool = Field(description="False: this engine cannot work out a drive, so nothing is said about leaving.")


class NudgeSettings(BaseModel):
    on: bool = Field(description="Whether this engine makes nudges at all (VOXSCRIBE_NUDGES).")
    spoken: bool
    mostADay: int
    apartMin: int
    kinds: list[KindView]
    lately: list[NudgeView] = Field(description="Those that came last, the newest first, each with its reason.")


class KindIn(BaseModel):
    kind: Kind
    enabled: bool


class NudgeSettingsIn(BaseModel):
    spoken: bool | None = None
    kinds: list[KindIn] = Field(default_factory=list, max_length=len(s.KINDS))


class SampleIn(BaseModel):
    kind: Kind


class Respond(BaseModel):
    action: Action
    confirmed: bool = False


class Responded(BaseModel):
    nudge: NudgeView
    threadId: str | None = Field(None, description="The conversation that begins with it, for a step that is one.")


def _must_be_on(request: Request) -> None:
    if not schedule.on(request.app):
        raise EngineError("nudges_off", "nudges are switched off on this engine", 409)


def _view(app, n: s.Nudge) -> NudgeView:
    message, drive = n.payload.get("message", ""), travel.held(app, n.dedupe_key) if n.kind == s.LEAVE else None
    if not message or not passes(app, message):         # its words are gone, or the gate does not let them through
        message = f"{words.CALLED[n.kind]}."
    labels = {s.DO: words.DO_LABEL[n.kind], s.LATER: "Later", s.DISMISS: "Dismiss", s.NEVER: "Never for this kind"}
    return NudgeView(id=n.id, kind=n.kind, dedupeKey=n.dedupe_key, priority=n.priority, reason=n.payload.get("reason", ""), evidence=n.payload.get("evidence", []), message=message,
                     actions=[NudgeAction(action=a, label=labels[a], needsYes=a == s.DO and answers.needs_yes(n)) for a in s.ACTIONS], expiresAt=n.expires_at, status=n.status,
                     deliveredAt=n.delivered_at, how=n.payload.get("how", ""), response=n.response, sample=n.sample, driveMin=drive.minutes if drive else None,
                     mapsUrl=n.payload.get("url"), attribution=GOOGLE_MAPS if drive and not n.sample else None)


@router.get("", response_model=NudgeList, summary="What Vox has for the person now")
async def open_nudges(request: Request) -> NudgeList:
    if not schedule.on(request.app):
        return NudgeList(items=[])
    return NudgeList(items=[_view(request.app, n) for n in await s.Nudges.for_app(request.app).in_state(s.DELIVERED)])


async def _settings(app) -> NudgeSettings:
    store = s.Nudges.for_app(app)
    prefs = await store.prefs()
    return NudgeSettings(on=schedule.on(app), spoken=await store.spoken(), mostADay=budget.A_DAY, apartMin=int(budget.APART.total_seconds() / 60),
                         kinds=[KindView(kind=k, name=words.CALLED[k], about=words.ABOUT[k], enabled=p.enabled, often=round(p.weight, 3), ready=k != s.LEAVE or travel.there())
                                for k, p in prefs.items()], lately=[_view(app, n) for n in await store.told(LATELY)])


@router.get("/settings", response_model=NudgeSettings, summary="What Vox may bring up by itself, and what it brought up")
async def read_settings(request: Request) -> NudgeSettings:
    return await _settings(request.app)


@router.put("/settings", response_model=NudgeSettings, summary="Change what Vox may bring up by itself", dependencies=[Depends(may_change)])
async def write_settings(request: Request, body: NudgeSettingsIn) -> NudgeSettings:
    store = s.Nudges.for_app(request.app)
    if body.spoken is not None:
        await store.set_spoken(body.spoken)
    for k in body.kinds:
        await store.switch(k.kind, k.enabled)
        if not k.enabled:
            for n in await store.gone((k.kind,), ()):
                schedule.changed(n)
    schedule.replan(request.app)
    return await _settings(request.app)


@router.post("/sample", response_model=NudgeView, summary="Send me a sample", dependencies=[Depends(may_change)])
async def send_sample(request: Request, body: SampleIn) -> NudgeView:
    _must_be_on(request)
    return _view(request.app, await answers.sample(request.app, body.kind))


@router.post("/{nudge_id}/respond", response_model=Responded, summary="The person's answer to a nudge", dependencies=[Depends(may_change)])
async def respond(request: Request, nudge_id: str, body: Respond) -> Responded:
    _must_be_on(request)
    n = await s.Nudges.for_app(request.app).get(nudge_id)
    if n is None:
        raise EngineError("not_found", "there is no such nudge", 404)
    try:
        done = await answers.respond(request.app, n, body.action, confirmed=body.confirmed)
    except answers.NeedsYes:
        raise EngineError("needs_yes", "this changes a record: ask the person, and send it with confirmed", 409) from None
    if done is None:
        raise EngineError("already_answered", "it was answered before, or it is over", 409)
    view = _view(request.app, done.nudge)
    thread = await conversation(request.app, view.message, asked="Help me with this.", answer=GO_OVER[n.kind]) if done.opens == answers.CHAT and not n.sample else None
    return Responded(nudge=view, threadId=thread)
