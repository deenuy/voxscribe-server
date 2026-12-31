"""A warm word from Vox about once an hour (app/local/checkins/).

    GET    /v1/checkins/settings        whether, how often, between which hours, by voice or not, until when it is put off, when the next is due
    PUT    /v1/checkins/settings        the same, changed
    POST   /v1/checkins/preview         one, written now and kept nowhere, to see what they are like
    POST   /v1/checkins/snooze          put them off for some minutes
    DELETE /v1/checkins/snooze          no longer put off
    POST   /v1/checkins/quiet           quiet days: today when no day is named, or a stretch. No check-in comes, reminders still do
    DELETE /v1/checkins/quiet/{id}      a stretch is taken back
    PUT    /v1/checkins/quiet-weekdays  the weekdays that are always quiet
    POST   /v1/checkins/back            the person is back: the quiet ends today
    POST   /v1/checkins/{id}/shown      a device asks for the one that is due. The first has it, with its words; 409 for every other.
                                        When the person chose to hear them, the voice client is asked to say them, and listens for an answer
    POST   /v1/checkins/{id}/blocked    the device cannot show it now (a code says why): the next try is a quarter of an hour later
    POST   /v1/checkins/{id}/reply      the person's answer: good, help or later. "help" begins a conversation with the check-in in it

The event `checkin.due` carries the identifier and no word. Personal product only.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from app.local import assembled, events
from app.local.checkins import quiet, schedule
from app.local.checkins import store as s
from app.local.errors import EngineError
from app.local.moods import service as moods
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/checkins", tags=["checkins"], dependencies=[Depends(personal_only)])

HELP_ASKED = "I could use a hand."
HELP_ANSWER = "I'm here. Tell me what you need."


class QuietDays(BaseModel):
    id: str
    fromDay: date
    toDay: date
    label: str


class QuietDaysIn(BaseModel):
    fromDay: date | None = Field(None, description="Not said: today.")
    toDay: date | None = Field(None, description="Not said: the same day.")
    label: str = Field("", max_length=40)


class QuietWeekdays(BaseModel):
    weekdays: list[int] = Field(max_length=7)


class CheckinSettings(BaseModel):
    on: bool = Field(description="Whether this engine makes check-ins at all (VOXSCRIBE_CHECKINS).")
    enabled: bool
    intervalMin: int
    fromHour: int
    toHour: int
    spoken: bool
    snoozedUntil: datetime | None
    nextDueAt: datetime | None
    quietUntil: date | None = Field(description="The last of the quiet days that run now. Null: today is not quiet.")
    quietDays: list[QuietDays]
    quietWeekdays: list[int] = Field(description="Always quiet. Monday is 0.")


class CheckinSettingsIn(BaseModel):
    enabled: bool = False
    intervalMin: int = Field(60, ge=20, le=480)
    fromHour: int = Field(9, ge=0, le=23)
    toHour: int = Field(21, ge=1, le=24)
    spoken: bool = False


class Snooze(BaseModel):
    minutes: int = Field(120, ge=5, le=1440)


class Preview(BaseModel):
    text: str


class Shown(BaseModel):
    id: str
    text: str
    spoken: bool


class ShownBy(BaseModel):
    device: str = Field("", max_length=60, pattern=r"^[\w .-]*$")


class Blocked(BaseModel):
    reason: Literal["locked", "away", "voice", "media", "sharing", "focus", "no_robot", "other"] = "other"


class Reply(BaseModel):
    reply: Literal["good", "help", "later"]


class Replied(BaseModel):
    threadId: str | None = Field(None, description="For help: the conversation that begins with the check-in.")


async def _view(request: Request, settings: s.Settings) -> CheckinSettings:
    stretches = await s.Checkins.for_app(request.app).stretches()
    today = quiet.today_of(request.app)
    return CheckinSettings(on=schedule.on(request.app), enabled=settings.enabled, intervalMin=settings.interval_min, fromHour=settings.from_hour,
                           toHour=settings.to_hour, spoken=settings.spoken, snoozedUntil=settings.snoozed_until, nextDueAt=settings.next_due_at,
                           quietUntil=quiet.last_day(today, settings, stretches), quietWeekdays=sorted(settings.quiet_weekdays),
                           quietDays=[QuietDays(id=q.id, fromDay=q.from_day, toDay=q.to_day, label=q.label) for q in stretches if q.to_day >= today])


def _replan(request: Request) -> None:
    scheduler = getattr(request.app.state, "due_scheduler", None)
    if scheduler is not None:
        scheduler.notify()


def _must_be_on(request: Request) -> None:
    if not schedule.on(request.app):
        raise EngineError("checkins_off", "check-ins are switched off on this engine", 409)


def _known(checkin_id: str) -> str:
    if not s.is_id(checkin_id):
        raise EngineError("not_found", "there is no such check-in", 404)
    return checkin_id.lower()


@router.get("/settings", response_model=CheckinSettings, summary="How Vox checks in")
async def read_settings(request: Request) -> CheckinSettings:
    return await _view(request, await s.Checkins.for_app(request.app).settings())


@router.put("/settings", response_model=CheckinSettings, summary="Change how Vox checks in", dependencies=[Depends(may_change)])
async def write_settings(request: Request, body: CheckinSettingsIn) -> CheckinSettings:
    if body.toHour <= body.fromHour:
        raise EngineError("invalid_request", "the last hour has to be after the first", 400)
    kept = await s.Checkins.for_app(request.app).save(enabled=body.enabled, interval_min=body.intervalMin, from_hour=body.fromHour,
                                                       to_hour=body.toHour, spoken=body.spoken)
    _replan(request)
    return await _view(request, kept)


@router.post("/preview", response_model=Preview, summary="One check-in, to see what they are like", dependencies=[Depends(may_change)])
async def preview(request: Request) -> Preview:
    store = s.Checkins.for_app(request.app)
    return Preview(text=await schedule.make(request.app, store, await store.settings(), assembled.now_of(request.app), keep=False))


@router.post("/snooze", response_model=CheckinSettings, summary="Put the check-ins off", dependencies=[Depends(may_change)])
async def snooze(request: Request, body: Snooze) -> CheckinSettings:
    store = s.Checkins.for_app(request.app)
    await store.set(snoozed_until=assembled.now_of(request.app) + timedelta(minutes=body.minutes))
    return await _view(request, await store.settings())


@router.delete("/snooze", response_model=CheckinSettings, summary="No longer put off", dependencies=[Depends(may_change)])
async def unsnooze(request: Request) -> CheckinSettings:
    store = s.Checkins.for_app(request.app)
    await store.set(snoozed_until=None)
    return await _view(request, await store.settings())


@router.post("/quiet", response_model=CheckinSettings, summary="Quiet days", dependencies=[Depends(may_change)])
async def add_quiet(request: Request, body: QuietDaysIn | None = None) -> CheckinSettings:
    body, today, store = body or QuietDaysIn(), quiet.today_of(request.app), s.Checkins.for_app(request.app)
    first = body.fromDay or today
    last = body.toDay or first
    if last < first or last < today or (last - first).days > quiet.LONGEST or (first - today).days > 2 * quiet.LONGEST:
        raise EngineError("invalid_request", "the last day has to be after the first and not over, within a year", 400)
    if len(await store.stretches()) >= quiet.MOST_STRETCHES:
        raise EngineError("too_many", "there are too many stretches of quiet days already", 409)
    await quiet.add(request.app, first, last, " ".join(body.label.split()))
    return await _view(request, await store.settings())


@router.delete("/quiet/{quiet_id}", response_model=CheckinSettings, summary="Take quiet days back", dependencies=[Depends(may_change)])
async def drop_quiet(request: Request, quiet_id: str) -> CheckinSettings:
    store = s.Checkins.for_app(request.app)
    if not await store.drop_stretch(quiet_id):
        raise EngineError("not_found", "there are no such quiet days", 404)
    await quiet.changed(request.app)
    return await _view(request, await store.settings())


@router.put("/quiet-weekdays", response_model=CheckinSettings, summary="Weekdays that are always quiet", dependencies=[Depends(may_change)])
async def quiet_weekdays(request: Request, body: QuietWeekdays) -> CheckinSettings:
    days = sorted(set(body.weekdays))
    if any(d < 0 or d > 6 for d in days) or len(days) > 6:
        raise EngineError("invalid_request", "weekdays are 0 to 6, and one of them is not quiet: to have no check-ins at all, turn them off", 400)
    await quiet.changed(request.app, quiet_weekdays=days)
    return await _view(request, await s.Checkins.for_app(request.app).settings())


@router.post("/back", response_model=CheckinSettings, summary="The person is back", dependencies=[Depends(may_change)])
async def back(request: Request) -> CheckinSettings:
    await quiet.back(request.app)
    return await _view(request, await s.Checkins.for_app(request.app).settings())


@router.post("/{checkin_id}/shown", response_model=Shown, summary="A device takes the check-in that is due", dependencies=[Depends(may_change)])
async def shown(request: Request, checkin_id: str, body: ShownBy | None = None) -> Shown:
    _must_be_on(request)
    store = s.Checkins.for_app(request.app)
    taken = await store.show(_known(checkin_id), body.device if body else "")
    if taken is None:
        raise EngineError("already_shown", "another device has it, or it is too old to show", 409)
    spoken = (await store.settings()).spoken and (await moods.for_checkin(request.app)).aloud
    if spoken:          # the voice client asks for the words (routers/notifications.py), when nobody speaks
        events.publish("notification.line", {"notificationId": taken.id})
    return Shown(id=taken.id, text=taken.text, spoken=spoken)


@router.post("/{checkin_id}/blocked", status_code=204, summary="The device cannot show it now", dependencies=[Depends(may_change)])
async def blocked(request: Request, checkin_id: str, body: Blocked | None = None) -> Response:
    _must_be_on(request)
    store = s.Checkins.for_app(request.app)
    if await store.settle(_known(checkin_id), s.BLOCKED, only_from=(s.MADE,)):
        await store.set(next_due_at=assembled.now_of(request.app) + schedule.RETRY)
        _replan(request)
    return Response(status_code=204)


@router.post("/{checkin_id}/reply", response_model=Replied, summary="The person's answer to a check-in", dependencies=[Depends(may_change)])
async def reply(request: Request, checkin_id: str, body: Reply) -> Replied:
    _must_be_on(request)
    store = s.Checkins.for_app(request.app)
    checkin = await store.get(_known(checkin_id))
    if checkin is None:
        raise EngineError("not_found", "there is no such check-in", 404)
    if body.reply == s.LATER:
        await store.settle(checkin.id, s.SNOOZED, reply=s.LATER, only_from=(s.MADE, s.SHOWN, s.IGNORED))
        await store.set(snoozed_until=assembled.now_of(request.app) + schedule.LATER)
        return Replied()
    await store.settle(checkin.id, s.REPLIED, reply=body.reply, only_from=(s.MADE, s.SHOWN, s.IGNORED))
    return Replied(threadId=await conversation(request.app, checkin.text) if body.reply == s.HELP else None)


async def conversation(app, said: str, *, asked: str = HELP_ASKED, answer: str = HELP_ANSWER) -> str | None:
    """A conversation that begins with the check-in, so that what the person writes or says next has it before it."""
    from app.local.ask import aims
    from app.local.ask.store import AskStore

    store, run = AskStore(app.state.store.pool), str(uuid.uuid4())
    thread, _, _ = await store.begin(run, asked, None, ())
    await store.way(run, aims.TALK, "")
    await store.save(run, {"answer": f"{said}\n\n{answer}", "sources": [], "steps": [], "gaps": [], "notices": [], "ms": 0,
                           "checks": {"answered": True, "claims": 0, "unsupported": [], "byCode": True}}, "")
    return thread
