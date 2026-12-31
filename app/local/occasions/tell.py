"""Telling the person what is ahead, once (VOX-JDG-003, VOX-NTF). Everything is decided here by rule and stands in rows, so
an engine that is stopped at any step goes on where it was.

    raised      its time has come: a row in the outbox, and the occasion is due (one transaction)
    last look   the calendar is read again. Gone: withdrawn. Moved: it is not due any more
    may I speak the voice client gets an identifier (event `notification.line`) and has ANSWER to fetch the line or to say
                no with a code. No answer is a no
    the line    is made when it is fetched, after one more look, with the time that is really left; the gate decides it
    receipt     "said" at its end. Cut short, refused, or no answer: a banner on the Mac
    not now     somebody is speaking: asked again every AGAIN, until a fifth of the time that was left has passed
    quiet hours no sound. It waits for their end; if the entry begins before that, a banner without a sound

One thing cannot be settled by any row: the line was fetched, and then neither "said" nor "not said" ever came, because the
program on the Mac was killed while it spoke. It is not said again. A banner without a sound shows it, so at worst the
person hears it and sees it.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial

from app.local import people
from app.local.chief_of_staff import sources
from app.local.occasions import lines, rules
from app.local.occasions import store as s
from app.local.occasions.look import AT_ONCE, LookAhead, tell_at
from app.local.outbox import store as o
from app.local.tools.network import product_mode
from app.local.voice.adapters.gate_policy import passes
from app.local.voice.reminder_dialog import in_quiet_hours, quiet_hours_policy

log = logging.getLogger("app.local.occasions.tell")

LINE_EVENT = "notification.line"
ANSWER = timedelta(seconds=5)               # for the voice client, to fetch the line or to say no
IN_HAND = timedelta(seconds=20)             # for one step of ours, the last look with it
AGAIN = timedelta(seconds=30)               # after "somebody is speaking"
STILL_KNOWN = timedelta(minutes=15)         # what was read this long ago may still be told when the last look fails
SOON = ("person_speaking", "in_conversation")       # what passes by itself in a moment
RECORDING_AT_MOST = "4 hours"               # a recording older than this was left behind by a crash
KINDS = (o.INTERVIEW, o.APPOINTMENT)


@dataclass(frozen=True)
class Opening:
    """The line for the voice client, before the gate."""

    line: str
    neutral: str
    asks: bool
    listen: bool


async def recording(app) -> bool:
    """Whether the person records something now. Nobody speaks into that."""
    async with app.state.store.pool.connection() as conn:
        row = await (await conn.execute(
            "SELECT 1 FROM meetings WHERE status = 'recording' AND origin IS DISTINCT FROM 'wake'"
            f" AND started_at > now() - interval '{RECORDING_AT_MOST}' LIMIT 1")).fetchone()
    return row is not None


class Teller:
    def __init__(self, app) -> None:
        self._app = app
        self._look = LookAhead.of(app)

    @property
    def _outbox(self) -> o.Outbox:
        return o.Outbox.for_app(self._app)

    @property
    def _store(self) -> s.OccasionStore:
        return s.OccasionStore.for_app(self._app)

    # ── for the scheduler ────────────────────────────────────────────────────

    async def next_at(self) -> datetime | None:
        """When a row that waits is to be looked at again."""
        if product_mode(self._app) != "personal":
            return None
        now = self._look.now()
        times = [n.lease_until or n.next_at or now for n in await self._outbox.waiting(*KINDS)]
        return max(min(times), now + AT_ONCE) if times else None

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if product_mode(self._app) != "personal":
            return None
        now = self._look.now()
        await self._raise(now)
        await self._withdraw_gone()
        ready = [n for n in await self._outbox.waiting(*KINDS) if (n.lease_until or n.next_at or now) <= now]
        taken = [t for n in ready if (t := await self._outbox.take(n.id, now, IN_HAND)) is not None]
        await self._settle_missed(now)
        return partial(self._tell_each, taken) if taken else None

    async def _raise(self, now: datetime) -> None:
        """What has come to its time becomes a row in the outbox. The key makes a second one impossible."""
        settings = await self._store.settings()
        for x in await self._store.ahead(now):
            at = tell_at(x, settings)
            if at is None or at > now:
                continue
            after = replace(x, state=s.DUE, again_at=None, again=x.again + 1 if x.again_at is not None else x.again,
                            step=None, step_at=None)
            certain = x.kind == rules.INTERVIEW and x.sure == rules.CERTAIN
            async with self._store.transaction() as conn:
                await self._outbox.put(key=after.key, kind=o.INTERVIEW if certain else o.APPOINTMENT, ref=x.id, now=now,
                                       about_at=x.starts_at, until_at=x.starts_at, conn=conn)
                await self._store.change(after, now, conn=conn)
            self._store.tell(after)

    async def _withdraw_gone(self) -> None:
        """A row, or a banner that stands on the screen, about an entry that is gone, moved or put away."""
        for n in await self._outbox.waiting(*KINDS):
            x = await self._store.get(n.ref)
            if x is None or x.key != n.key or x.state in (s.WITHDRAWN, s.CLOSED) or not x.tell:
                await self._outbox.withdraw(n.id)

    async def _settle_missed(self, now: datetime) -> None:
        """What nobody received before it began, and rows whose receipt was the last thing before a stop."""
        for x in await self._store.in_state(s.DUE):
            notice = await self._outbox.about_key(x.key)
            if notice is None or notice.waits:
                continue
            state = {o.TOLD: s.TOLD, o.SEEN: s.TOLD, o.MISSED: s.MISSED, o.WITHDRAWN: s.FOUND}[notice.state]
            if state != s.FOUND or x.tell:          # withdrawn, and wanted after all
                await self._store.change(x, now, state=state, told_start=x.starts_at if state == s.TOLD else x.told_start)

    # ── one row ──────────────────────────────────────────────────────────────

    async def _tell_each(self, notices: list[o.Notice]) -> None:
        for notice in notices:
            try:
                await self._tell(notice)
            except Exception as exc:  # noqa: BLE001 - its lease runs out, and it is tried again
                log.warning("occasions: telling id=%s failed error=%s", notice.id, type(exc).__name__)
        self._look.wake()

    async def _tell(self, notice: o.Notice) -> None:
        now = self._look.now()
        x = await self._still_there(notice)
        if x is None:
            return
        if not await self._read_lately(now):
            log.info("occasions: id=%s waits, the calendar cannot be read", notice.id)
            await self._outbox.let_go(notice.id, next_at=now + timedelta(minutes=1))
            return
        tries = {t.channel: t for t in await self._outbox.tries(notice.id)}         # the newest of each channel
        quiet_until = self._quiet_until(now, notice.about_at)
        if quiet_until is not None and quiet_until < notice.about_at:
            await self._outbox.let_go(notice.id, next_at=quiet_until)
            return
        voice = tries.get(o.VOICE)
        if voice is not None and voice.state == o.ASKED:            # asked, and no answer in time
            await self._outbox.receipt(notice.id, o.VOICE, o.REFUSED, now, reason="no_answer")
        elif voice is None or self._later(voice, notice, now):
            why = "quiet_hours" if quiet_until is not None else "recording" if await recording(self._app) else None
            if why is None and await self._outbox.begin(notice.id, o.VOICE, now):
                await self._outbox.hold(notice.id, now + ANSWER)
                self._publish(LINE_EVENT, {"notificationId": notice.id})
                log.info("occasions: id=%s asked the voice client", notice.id)
                return
            log.info("occasions: id=%s not aloud reason=%s", notice.id, why)
        elif voice.state == o.REFUSED and voice.reason in SOON and self._time_to_wait(notice, now):
            await self._outbox.let_go(notice.id, next_at=max(now, (voice.ended_at or now) + AGAIN))
            return
        text = self._look.title_of(x) if notice.kind == o.APPOINTMENT else None
        await self._outbox.let_go(notice.id, next_at=notice.until_at, text=text if text and passes(self._app, text) else None)
        unsure = voice is not None and voice.state in (o.GIVEN, o.UNKNOWN)
        await self._outbox.ask_banner(notice, now, quiet=quiet_until is not None or unsure)

    async def _still_there(self, notice: o.Notice) -> s.Occasion | None:
        """The occasion after the last look, or None when there is nothing to tell: the row is then withdrawn."""
        await self._look.fresh(within=timedelta(0), wait_s=sources.TIMEOUT_S + 0.5)
        x = await self._store.get(notice.ref)
        if x is None or x.state != s.DUE or not x.tell or x.key != notice.key or x.starts_at <= self._look.now():
            await self._outbox.withdraw(notice.id)
            log.info("occasions: id=%s withdrawn state=%s", notice.id, x.state if x else None)
            return None
        return x

    async def _read_lately(self, now: datetime) -> bool:
        good = self._look.seen.good_at
        return good is not None and now - good <= STILL_KNOWN

    def _later(self, voice: o.Try, notice: o.Notice, now: datetime) -> bool:
        """It said "not this moment", and that moment has passed."""
        return (voice.state == o.REFUSED and voice.reason in SOON and self._time_to_wait(notice, now)
                and now - (voice.ended_at or now) >= AGAIN)

    @staticmethod
    def _time_to_wait(notice: o.Notice, now: datetime) -> bool:
        return now - notice.created_at < (notice.about_at - notice.created_at) / 5

    def _quiet_until(self, now: datetime, latest: datetime) -> datetime | None:
        """When the quiet hours are over, `latest` at most; None outside them."""
        window, _ = quiet_hours_policy(self._app)
        at, tz = now, self._look.zone()
        while at < latest and in_quiet_hours(window, at.astimezone(tz)):
            at = (at + timedelta(minutes=1)).replace(second=0, microsecond=0)
        return None if at == now else min(at, latest)

    def _publish(self, kind: str, payload: dict) -> None:
        from app.local import events

        events.publish(kind, payload)

    # ── what the routes ask ──────────────────────────────────────────────────

    async def opening(self, notice_id: str) -> Opening | None:
        """The line, for a voice client that says it may speak now. None when there is nothing to say any more."""
        notice = await self._outbox.get(notice_id)
        if notice is None or notice.state != o.TAKEN:
            return None
        await self._outbox.hold(notice.id, self._look.now() + IN_HAND)
        x = await self._still_there(notice)
        if x is None:
            return None
        person, now = await people.People.for_app(self._app).read(), self._look.now()
        line, neutral = lines.opening(x, now=now, name=person.called if person else None, title=self._look.title_of(x))
        asks = lines.asks(x, now)
        return Opening(line, neutral, asks, asks and (await self._store.settings()).listen)

    async def given(self, notice_id: str) -> bool:
        """The line goes out now. False when it went out before."""
        now = self._look.now()
        if not await self._outbox.give(notice_id, now):
            return False
        await self._outbox.hold(notice_id, now + o.RECEIPT_WAIT)
        self._look.wake()
        return True

    async def received(self, notice: o.Notice, state: str) -> None:
        """A receipt came. Told by any way is told, and the question that goes with it is open."""
        if notice.kind not in KINDS or state not in (o.SAID, o.SHOWN, o.SEEN):
            return
        x, now = await self._store.get(notice.ref), self._look.now()
        if x is not None and x.state == s.DUE and x.key == notice.key:
            ask = lines.asks(x, now)
            await self._store.change(x, now, state=s.TOLD, told_start=x.starts_at, step="asked" if ask else None,
                                     step_at=now if ask else None)
