"""What is ahead in the calendar that the assistant tells about by itself (VOX-JDG-002).

    GET  /v1/occasions                 the ones of the next 26 hours, with when they are told, and whether the calendar
                                       could be read
    POST /v1/occasions/{id}/answer     what the person says about one: interview, not_interview (kept for the entry and
                                       its series), dont_tell, tell; and to "Are you prepared?": ready, not_today, later
                                       (with `minutes`)
    GET  /v1/occasions/{id}/preparation    what the records have about it, and what they do not
    GET  /v1/occasions/settings        how long before, and which words name an interview
    PUT  /v1/occasions/settings

Personal product only. A title comes from the calendar at that moment and is null when the response gate refuses it.
"""
from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from app.local.errors import ConflictError, EngineError, NotFoundError
from app.local.occasions import answers, rules, store
from app.local.occasions.look import LookAhead, tell_at
from app.local.outbox.store import Outbox
from app.local.routers._control import may_change, personal_only
from app.local.voice.adapters.gate_policy import passes

router = APIRouter(prefix="/v1/occasions", tags=["occasions"], dependencies=[Depends(personal_only)])

Minutes = Literal[30, 60, 120]


class OccasionItem(BaseModel):
    id: str
    kind: Literal["interview", "appointment"]
    sure: Literal["certain", "maybe"]       # maybe: the person has not said yet whether it is one
    title: str | None
    startsAt: datetime
    endsAt: datetime
    state: Literal["found", "asked", "due", "told", "closed", "missed"]
    tellAt: datetime | None                 # null: it is not told, or it was
    question: bool                          # it was told, and "Are you prepared?" waits for an answer or had one


class OccasionList(BaseModel):
    items: list[OccasionItem]
    calendar: Literal["ok", "not_connected", "failed", "never_looked"]
    lookedAt: datetime | None               # when the calendar was last read


class OccasionAnswer(BaseModel):
    answer: Literal["interview", "not_interview", "dont_tell", "tell", "ready", "not_today", "later"]
    minutes: int = Field(default=20, ge=1, le=24 * 60)      # for "later"


class Finding(BaseModel):
    source: str                             # where it is from, in plain words
    text: str


class PreparationView(BaseModel):
    entry: str
    found: list[Finding]
    missing: str | None                     # what was looked at and had nothing


class OccasionSettings(BaseModel):
    interviewMinutes: Minutes | None = 60   # null: interviews are not told
    appointmentMinutes: Minutes | None = None
    calendars: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]] = Field(
        default=[], max_length=20)          # what stands in these is an interview
    listenForAnswer: bool = False           # after "Are you prepared?" the microphone listens for eight seconds


class OccasionSettingsView(OccasionSettings):
    words: list[str]                        # what in a title names an interview


def _view(app, look: LookAhead, x: store.Occasion, settings: store.Settings) -> OccasionItem:
    title = look.title_of(x)
    return OccasionItem(id=x.id, kind=x.kind, sure=x.sure, title=title if title and passes(app, title) else None,
                        startsAt=x.starts_at, endsAt=x.ends_at, state=x.state, tellAt=tell_at(x, settings),
                        question=answers.is_question(x, look.now()))


async def _found(request: Request, occasion_id: str) -> store.Occasion:
    try:
        found = await store.OccasionStore.for_app(request.app).get(str(uuid.UUID(occasion_id)))
    except ValueError:
        found = None
    if found is None:
        raise NotFoundError(f"occasion {occasion_id} not found")
    return found


@router.get("", response_model=OccasionList)
async def list_occasions(request: Request) -> OccasionList:
    app = request.app
    look, mine = LookAhead.of(app), store.OccasionStore.for_app(app)
    settings = await mine.settings()
    if not settings.off:
        await look.fresh()
    return OccasionList(items=[_view(app, look, x, settings) for x in await mine.ahead(look.now())],
                        calendar=look.seen.state, lookedAt=look.seen.good_at)


@router.get("/settings", response_model=OccasionSettingsView)
async def read_settings(request: Request) -> OccasionSettingsView:
    s = await store.OccasionStore.for_app(request.app).settings()
    return OccasionSettingsView(interviewMinutes=s.interview_minutes, appointmentMinutes=s.appointment_minutes,
                                calendars=list(s.calendars), listenForAnswer=s.listen, words=list(rules.WORDS))


@router.put("/settings", response_model=OccasionSettingsView, dependencies=[Depends(may_change)])
async def write_settings(request: Request, body: OccasionSettings) -> OccasionSettingsView:
    app = request.app
    mine = store.OccasionStore.for_app(app)
    before = await mine.settings()
    await mine.save_settings(replace(before, interview_minutes=body.interviewMinutes, calendars=tuple(body.calendars),
                                     appointment_minutes=body.appointmentMinutes, listen=body.listenForAnswer))
    LookAhead.of(app).seen.tried_at = None      # what is told now is looked up again at once
    _replan(app)
    return await read_settings(request)


@router.post("/{occasion_id}/answer", response_model=OccasionItem, dependencies=[Depends(may_change)])
async def answer(request: Request, occasion_id: str, body: OccasionAnswer) -> OccasionItem:
    app, x = request.app, await _found(request, occasion_id)
    look, mine = LookAhead.of(app), store.OccasionStore.for_app(app)
    now = look.now()
    if body.answer in ("ready", "not_today", "later"):
        after = await _to_the_question(app, x, body, now)
    elif body.answer in ("interview", "not_interview"):
        after = await mine.answer(x, body.answer == "interview", now)
    else:
        after = await mine.change(x, now, tell=body.answer == "tell")
    if body.answer in ("not_interview", "dont_tell"):
        outbox = Outbox.for_app(app)
        for notice in await outbox.waiting(rules.INTERVIEW, rules.APPOINTMENT):
            if notice.ref == x.id:
                await outbox.withdraw(notice.id)
    _replan(app)
    return _view(app, look, after, await mine.settings())


async def _to_the_question(app, x: store.Occasion, body: OccasionAnswer, now: datetime) -> store.Occasion:
    if not answers.is_question(x, now):
        raise ConflictError("there is no question about it")
    talk = answers.Talk(app)
    if body.answer == "later":
        at = now + timedelta(minutes=body.minutes)
        if at >= x.starts_at:
            latest = talk.latest(x)
            raise EngineError("after_the_start", "that is after it begins", 409, {"latest": latest.isoformat() if latest else None})
        await talk.later(x, at)
    else:
        await (talk.ready(x) if body.answer == "ready" else talk.not_today(x))
    return await store.OccasionStore.for_app(app).get(x.id)


@router.get("/{occasion_id}/preparation", response_model=PreparationView)
async def preparation(request: Request, occasion_id: str) -> PreparationView:
    """Every line has passed the gate; one that did not is left out."""
    app, x = request.app, await _found(request, occasion_id)
    made = await answers.Talk(app).prepared(x)
    return PreparationView(entry=made.entry if passes(app, made.entry) else "", missing=made.missing,
                           found=[Finding(source=where, text=text) for where, text in made.found if passes(app, text)])


def _replan(app) -> None:
    scheduler = getattr(app.state, "due_scheduler", None)
    if scheduler is not None:
        scheduler.notify()
