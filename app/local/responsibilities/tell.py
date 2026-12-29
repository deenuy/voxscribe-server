"""Telling the person what a watch found, once and at once (VOX-WCH-005, VOX-NTF). The row in the outbox was written with the finding
(look.py). Here it goes to a channel:

    may I speak     the voice client gets an identifier (event `notification.line`) and has ANSWER to fetch the line or to say no
    not now         somebody is speaking: asked once more after AGAIN
    otherwise       a banner on the Mac, and the app's list. A Mac that is away finds both when it is back: the row stays open for
                    two weeks, and is told only when a receipt says so
    quiet hours     no sound. It waits for their end, unless the person allowed this watch to wake them

A phone is one more channel. To add it: where the banner is asked for, call `begin(id, PHONE)`, send, and bring the answer of the
provider to `receipt()` (outbox/__init__.py).
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from functools import partial

from app.local.occasions.tell import ANSWER, IN_HAND, LINE_EVENT, SOON, Opening
from app.local.outbox import store as o
from app.local.responsibilities import lines
from app.local.responsibilities import store as s
from app.local.responsibilities.look import now_of, replan
from app.local.tools.network import product_mode
from app.local.voice.reminder_dialog import in_quiet_hours, quiet_hours_policy
from app.local.voice.reminder_store import device_zone, zone

log = logging.getLogger("app.local.responsibilities.tell")

AGAIN = timedelta(seconds=20)
LATE = timedelta(seconds=40)            # after this a banner comes, also when somebody still speaks


def stage_of(notice: o.Notice) -> str:
    """`watch:<watch>:<stage>:<what it is about>`"""
    return notice.key.split(":")[2]


async def line_of(app, notice: o.Notice) -> tuple[str, str] | None:
    """(the line, the same without anything from outside), made from the rows at the moment it is wanted."""
    store, stage = s.Store.for_app(app), stage_of(notice)
    w = await store.get(notice.ref)
    if w is None:
        return None
    if notice.text:                     # as the gate let it through when it was found
        return notice.text, lines.neutral(stage)
    about = notice.key.split(":")[3]
    finding = await store.finding(about) if stage in lines.WITH_FINDING else None
    if stage in lines.WITH_FINDING and finding is None:
        return None
    tz = zone(device_zone(getattr(app.state, "settings", None)))
    return lines.line(stage, w, finding, now=now_of(app), tz=tz), lines.neutral(stage)


class WatchTeller:
    def __init__(self, app) -> None:
        self._app = app

    @property
    def _outbox(self) -> o.Outbox:
        return o.Outbox.for_app(self._app)

    # ── for the scheduler (AlsoDue) ──────────────────────────────────────────

    async def next_at(self) -> datetime | None:
        if product_mode(self._app) != "personal":
            return None
        now = now_of(self._app)
        times = [n.lease_until or n.next_at or now for n in await self._outbox.waiting(o.WATCH)]
        return max(min(times), now + timedelta(milliseconds=200)) if times else None

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if product_mode(self._app) != "personal":
            return None
        now = now_of(self._app)
        ready = [n for n in await self._outbox.waiting(o.WATCH) if (n.lease_until or n.next_at or now) <= now]
        taken = [t for n in ready if (t := await self._outbox.take(n.id, now, IN_HAND)) is not None]
        return partial(self._each, taken) if taken else None

    async def _each(self, notices: list[o.Notice]) -> None:
        for notice in notices:
            try:
                await self._tell(notice)
            except Exception as exc:  # noqa: BLE001 - its lease runs out, and it is tried again
                log.warning("watch: telling id=%s failed error=%s", notice.id, type(exc).__name__)
        replan(self._app)

    async def _tell(self, notice: o.Notice) -> None:
        now = now_of(self._app)
        w = await s.Store.for_app(self._app).get(notice.ref)
        if w is None or w.state in (s.CANCELLED, s.PAUSED):
            await self._outbox.withdraw(notice.id)
            return
        if not w.wakes and (until := self._quiet_until(now)) is not None:
            await self._outbox.let_go(notice.id, next_at=until)
            log.info("watch: notice=%s waits for the end of the quiet hours", notice.id)
            return
        voice = next((t for t in reversed(await self._outbox.tries(notice.id)) if t.channel == o.VOICE), None)
        if voice is not None and voice.state == o.ASKED:            # no answer in time is a no
            await self._outbox.receipt(notice.id, o.VOICE, o.REFUSED, now, reason="no_answer")
        elif voice is None or voice.state == o.REFUSED and voice.reason in SOON and now - notice.created_at < LATE:
            if voice is not None and now - (voice.ended_at or now) < AGAIN:
                await self._outbox.let_go(notice.id, next_at=(voice.ended_at or now) + AGAIN)
                return
            if await self._outbox.begin(notice.id, o.VOICE, now):
                await self._outbox.hold(notice.id, now + ANSWER)
                self._publish(LINE_EVENT, {"notificationId": notice.id})
                return
        await self._outbox.let_go(notice.id, next_at=notice.until_at)       # open, until a receipt comes
        await self._outbox.ask_banner(notice, now, quiet=voice is not None and voice.state in (o.GIVEN, o.UNKNOWN))
        log.info("watch: notice=%s stage=%s banner asked", notice.id, stage_of(notice))

    def _quiet_until(self, now: datetime) -> datetime | None:
        window, _ = quiet_hours_policy(self._app)
        tz, at = zone(device_zone(getattr(self._app.state, "settings", None))), now
        while at < now + timedelta(days=1) and in_quiet_hours(window, at.astimezone(tz)):
            at = (at + timedelta(minutes=1)).replace(second=0, microsecond=0)
        return None if at == now else at

    def _publish(self, kind: str, payload: dict) -> None:
        from app.local import events

        events.publish(kind, payload)

    # ── what the routes ask ──────────────────────────────────────────────────

    async def opening(self, notice: o.Notice) -> Opening | None:
        """The line, for a voice client that says it may speak now."""
        if notice.state != o.TAKEN:
            return None
        await self._outbox.hold(notice.id, now_of(self._app) + IN_HAND)
        said = await line_of(self._app, notice)
        return Opening(*said, asks=False, listen=False) if said else None

    async def given(self, notice_id: str) -> bool:
        now = now_of(self._app)
        if not await self._outbox.give(notice_id, now):
            return False
        await self._outbox.hold(notice_id, now + o.RECEIPT_WAIT)
        replan(self._app)
        return True
