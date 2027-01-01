"""What the assistant told, or still has to tell (VOX-NTF).

    GET  /v1/notifications                 what the person has not opened yet, newest first, for the app's list
    GET  /v1/notifications/banners         what a banner is wanted for now, with the words for a locked screen beside it
    POST /v1/notifications/banners/again   the app was started: what its Mac refused to show since yesterday is wanted once more
    POST /v1/notifications/{id}/line       the line about something in the calendar or in the news, for the voice client that was asked by the
                                           event `notification.line` and may speak now. Given once. 409: nothing to say
                                           any more. Reminders have their own (/v1/reminders/{id}/line)
    POST /v1/notifications/{id}/receipts   what became of it on one channel. Said is the end of the line and not its
                                           beginning; shown is what the system confirmed; seen is what the person opened

An identifier is the same for every try and every channel, so a second banner replaces the first. A receipt that comes
twice, or late, is accepted. Its reason is a code: words are refused.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, StringConstraints

from app.local.ask.routines import prompt as routine_prompt
from app.local.ask.routines import service as routines
from app.local.checkins import schedule as checkins
from app.local.checkins.store import Checkins
from app.local.context import device_zone, zone
from app.local.errors import ConflictError, NotFoundError
from app.local.occasions.tell import Teller
from app.local.outbox import banner
from app.local.outbox import store as o
from app.local.responsibilities.tell import WatchTeller
from app.local.routers._control import may_change
from app.local.routers.voice_turns import SpokenSentence
from app.local.turns import due
from app.local.voice.adapters.gate_policy import passes
from app.local.voice.reminder_dialog import in_quiet_hours, quiet_hours_policy

router = APIRouter(prefix="/v1/notifications", tags=["notifications"])

Kind = Literal["reminder", "timer", "brief", "interview", "appointment", "watch", "routine", "work"]
State = Literal["open", "taken", "told", "seen", "withdrawn", "missed"]


class NotificationItem(BaseModel):
    id: str
    kind: Kind
    ref: str                    # the reminder, the brief, the occasion or the responsibility it is about
    text: str | None            # the person's own words, as the gate let them through
    aboutAt: datetime
    state: State
    toldAt: datetime | None


class NotificationList(BaseModel):
    items: list[NotificationItem]


class Words(BaseModel):
    title: str
    body: str


class Banner(BaseModel):
    id: str
    kind: Kind
    ref: str
    words: Words
    neutral: Words              # for a locked screen: the kind and the time only
    silent: bool


class BannerList(BaseModel):
    items: list[Banner]


class Receipt(BaseModel):
    channel: Literal["voice", "banner", "list"]
    state: Literal["said", "shown", "seen", "refused", "failed"]
    reason: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,40}$")] | None = None


class NotificationLine(BaseModel):
    """`sentences` is empty when the gate let nothing through. `listen`: the person turned on that the microphone listens
    for an answer after this line without the wake phrase, for eight seconds."""

    sentences: list[SpokenSentence]
    notificationId: str
    listen: bool = False


def _now(request: Request) -> datetime:
    clock = getattr(request.app.state, "clock", None)
    return clock() if clock is not None else datetime.now(UTC)


def _item(n: o.Notice) -> NotificationItem:
    return NotificationItem(id=n.id, kind=n.kind, ref=n.ref, text=n.text, aboutAt=n.about_at, state=n.state, toldAt=n.told_at)


@router.get("", response_model=NotificationList)
async def list_notifications(request: Request) -> NotificationList:
    return NotificationList(items=[_item(n) for n in await o.Outbox.for_app(request.app).unseen(_now(request))])


@router.get("/banners", response_model=BannerList)
async def list_banners(request: Request) -> BannerList:
    app, now = request.app, _now(request)
    tz = zone(device_zone(getattr(app.state, "settings", None)))
    wanted = []
    for notice, sound in await o.Outbox.for_app(app).banners(now):
        words, plain = banner.words(notice, now, tz), banner.neutral(notice, tz)
        if not passes(app, plain[1]):
            continue            # the gate is not there: nothing is shown, and the row stays open
        if not passes(app, f"{words[0]}. {words[1]}"):
            words = plain
        wanted.append(Banner(id=notice.id, kind=notice.kind, ref=notice.ref, silent=not sound,
                             words=Words(title=words[0], body=words[1]), neutral=Words(title=plain[0], body=plain[1])))
    return BannerList(items=wanted)


@router.post("/banners/again", status_code=204, dependencies=[Depends(may_change)])
async def ask_again(request: Request) -> None:
    """The app was started: what its Mac refused to show before is wanted once more, and stands in `/banners`."""
    app, now = request.app, _now(request)
    window, _ = quiet_hours_policy(app)
    await o.Outbox.for_app(app).banners_again(now, quiet=in_quiet_hours(window, now.astimezone(zone(device_zone(getattr(app.state, "settings", None))))))


@router.post("/{notification_id}/line", response_model=NotificationLine, dependencies=[Depends(may_change)])
async def notification_line(request: Request, notification_id: str) -> NotificationLine:
    app = request.app
    notice = await o.Outbox.for_app(app).get(notification_id) if _is_id(notification_id) else None
    if notice is None and _is_id(notification_id) and checkins.on(app):         # a check-in that the person chose to hear
        said = await Checkins.for_app(app).say(notification_id)
        sentence = await due.decided_line(app, notification_id, said, None) if said is not None else None
        if sentence is not None:        # decided by the gate and on record, as every line that Vox says by itself
            return NotificationLine(sentences=[SpokenSentence.of(sentence)], notificationId=notification_id, listen=True)
    if notice is None and (asked := await routine_prompt.fetch(app, notification_id)) is not None:     # a routine has something new: said once, and an answer is listened for
        sentence = await due.decided_line(app, notification_id, asked, None)
        if sentence is not None:
            return NotificationLine(sentences=[SpokenSentence.of(sentence)], notificationId=notification_id, listen=True)
    if notice is None and (line := getattr(app.state, "say_once", {}).pop(notification_id, None)) is not None:       # a line the person asked to hear (routers/moods.py)
        sentence = await due.decided_line(app, notification_id, line, None)
        if sentence is not None:
            return NotificationLine(sentences=[SpokenSentence.of(sentence)], notificationId=notification_id, listen=False)
    watch = notice is not None and notice.kind == o.WATCH
    teller = WatchTeller(app) if watch else Teller(app)
    opening = (await teller.opening(notice) if watch else await teller.opening(notification_id)) if notice is not None else None
    if opening is None:
        raise ConflictError("there is nothing to say")
    sentence = await due.decided_line(app, notification_id, opening.line, opening.neutral)
    if sentence is not None and not await teller.given(notification_id):
        raise ConflictError("it was given before")
    return NotificationLine(sentences=[SpokenSentence.of(sentence)] if sentence else [], notificationId=notification_id,
                            listen=opening.listen and sentence is not None)


@router.post("/{notification_id}/receipts", response_model=NotificationItem, dependencies=[Depends(may_change)])
async def take_receipt(request: Request, notification_id: str, body: Receipt) -> NotificationItem:
    app, now = request.app, _now(request)
    found = (await o.Outbox.for_app(app).receipt(notification_id, body.channel, body.state, now, reason=body.reason)
             if _is_id(notification_id) else None)
    if found is None:
        raise NotFoundError(f"notification {notification_id} not found")
    await Teller(app).received(found, body.state)
    if found.kind == o.ROUTINE and body.state == o.SEEN:        # opened here: read everywhere (VOX-GOL-005)
        await routines.seen(app, found.ref)
    scheduler = getattr(app.state, "due_scheduler", None)
    if scheduler is not None and found.waits:           # not told there: the next way is tried
        scheduler.notify()
    return _item(found)


def _is_id(text: str) -> bool:
    try:
        return str(uuid.UUID(text)) == text.lower()
    except ValueError:
        return False
