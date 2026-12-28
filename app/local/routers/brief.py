"""The morning brief, the weekly review and what the person set about them (VOX-AGT-014, 016, 018).

A brief is the tenant's own data and is returned as plain text. Words in it that came from outside have
passed the response gate, or are replaced. Personal mode only.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from app.local.chief_of_staff import context, watch
from app.local.chief_of_staff.brief import make, now_and_zone
from app.local.chief_of_staff.store import Brief, ChiefStore, Settings
from app.local.errors import EngineError
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1", tags=["brief"], dependencies=[Depends(personal_only)])

Kind = Literal["day", "week"]
Entry = Annotated[str, StringConstraints(strip_whitespace=True, max_length=context.MAX_CHARS)]


class BriefLine(BaseModel):
    kind: Literal["notice", "event", "reminder", "commitment", "approval", "mail", "agents", "weather"]
    source: str                 # where the fact came from, in plain words
    ref: str | None             # the record it came from, when there is one
    text: str
    detail: str                 # "Due today"; empty when there is nothing to add
    why: str                    # why it is in the brief, or was left out
    at: datetime | None
    aloud: bool                 # part of the short version


class MissingSource(BaseModel):
    sources: list[Literal["calendar", "mail", "weather"]]
    state: Literal["not_connected", "failed"]
    text: str


class BriefView(BaseModel):
    id: str
    kind: Kind
    origin: Literal["schedule", "request"]
    forDay: date
    madeAt: datetime
    ageSeconds: int
    current: bool               # false when it is about an earlier day
    sentence: str | None        # the one sentence of an empty day
    lines: list[BriefLine]      # the first ones matter most
    leftOut: list[BriefLine]
    leftOutCount: int
    missing: list[MissingSource]
    spoken: str


class LatestBrief(BaseModel):
    brief: BriefView | None     # null until one was made


class MakeBrief(BaseModel):
    kind: Kind = "day"


class ContextPerson(BaseModel):
    name: Entry
    who: Entry = ""


class ChiefSettings(BaseModel):
    enabled: bool               # whether a brief is made every day at `time`
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")     # on the engine's clock
    place: Entry | None = None  # where to look up the weather; null for none
    priorities: list[Entry] = Field(default=[], max_length=50)  # the first matters most
    people: list[ContextPerson] = Field(default=[], max_length=100)
    noise: list[Entry] = Field(default=[], max_length=100)


class ChiefSettingsView(ChiefSettings):
    timeZone: str


def _view(app, b: Brief) -> BriefView:
    now, tz = now_and_zone(app)
    return BriefView(id=b.id, kind=b.kind, origin=b.origin, forDay=b.for_day, madeAt=b.made_at,
                     ageSeconds=max(0, int((now - b.made_at).total_seconds())),
                     current=b.for_day == now.astimezone(tz).date(), spoken=b.spoken, **b.body)


@router.get("/brief", response_model=LatestBrief)
async def latest_brief(request: Request, kind: Kind = "day") -> LatestBrief:
    """The newest one, with its sources and its age. It is not made here."""
    found = await ChiefStore.for_app(request.app).latest(kind)
    return LatestBrief(brief=_view(request.app, found) if found else None)


@router.post("/brief", response_model=BriefView, dependencies=[Depends(may_change)])
async def make_brief(request: Request, body: MakeBrief | None = None) -> BriefView:
    """Make one now from what is stored and what the connected sources answer. No model is asked."""
    return _view(request.app, await make(request.app, kind=(body or MakeBrief()).kind))


def _settings(app, s: Settings, ctx: context.WorkingContext) -> ChiefSettingsView:
    return ChiefSettingsView(
        enabled=s.enabled, time=s.brief_time.strftime("%H:%M"), place=s.place, priorities=list(ctx.priorities),
        people=[ContextPerson(name=p.name, who=p.who) for p in ctx.people], noise=list(ctx.noise),
        timeZone=str(now_and_zone(app)[1]))


@router.get("/chief-of-staff/settings", response_model=ChiefSettingsView)
async def read_settings(request: Request) -> ChiefSettingsView:
    app = request.app
    return _settings(app, await ChiefStore.for_app(app).settings(), await context.read(app))


_WHY = {
    "too_long": "that is too long to keep", "too_many": "there are too many of these",
    "injection": "that reads like an instruction to the assistant",
    "secret": "that looks like a password or a key, which does not belong here",
    "personal_data": "leave out telephone numbers, mail addresses and account numbers",
}
_FIELD = {context.PRIORITY: "priorities", context.PERSON: "people", context.NOISE: "noise"}


@router.put("/chief-of-staff/settings", response_model=ChiefSettingsView, dependencies=[Depends(may_change)])
async def write_settings(request: Request, body: ChiefSettings) -> ChiefSettingsView:
    """Replace all of it. An entry that may not be kept is a 400 naming the list, and nothing changes."""
    app, store = request.app, ChiefStore.for_app(request.app)
    wanted = context.WorkingContext(tuple(body.priorities), tuple(context.Person(p.name, p.who) for p in body.people),
                                    tuple(body.noise))
    try:
        ctx = await context.replace(app, wanted)
    except context.ContextRefused as exc:
        raise EngineError("entry_refused", f"{_FIELD[exc.kind]}: {_WHY[exc.reason]}", 400,
                          {"list": _FIELD[exc.kind], "reason": exc.reason}) from None
    before = await store.settings()
    now, tz = now_and_zone(app)
    saved = await store.save_settings(enabled=body.enabled, brief_time=time.fromisoformat(body.time),
                                      place=body.place or None, local_now=now.astimezone(tz))
    if saved.enabled and not before.enabled:
        await watch.begin(app, watch.BRIEF)
    elif not saved.enabled:
        await watch.forget(app, watch.BRIEF)
    scheduler = getattr(app.state, "due_scheduler", None)
    if scheduler is not None:
        scheduler.notify()
    return _settings(app, saved, ctx)
