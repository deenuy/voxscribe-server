"""Whether something goes to the phone now. The scheduler asks this on each pass, at least once a minute, for each person.

Only while no app and no voice client of theirs is connected, for a minute and a half: a restart or a short break of the network is not
"away". Each thing goes once. That is written down before it is sent, so a stop in between costs the message and never doubles it. A
server that refused is asked again, three times at most. What went to the phone still waits in the app: a message that was taken is not
one that was read.

On a quiet day only reminders and timers go, because the person set them. In the quiet hours the phone makes no sound.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial

from app.local import assembled, cause, events, tenancy
from app.local.checkins import quiet
from app.local.checkins.store import Checkins
from app.local.context import device_zone, zone
from app.local.outbox import store as o
from app.local.phone import ntfy, words
from app.local.tools.network import network_decision, product_mode
from app.local.voice.reminder_dialog import in_quiet_hours, quiet_hours_policy

log = logging.getLogger("app.local.phone")

ALONE_S = 90.0
MOST_TRIES = 3
AT_ONCE = 5
THEIR_OWN = (o.REMINDER, o.TIMER)


@dataclass(frozen=True)
class Message:
    kind: str
    ref: str
    title: str
    text: str
    notice: bool = False


class Keeper:
    def __init__(self, app, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._app, self._monotonic = app, monotonic
        self._alone: dict[str | None, float] = {}

    async def next_at(self) -> datetime | None:
        return None                     # each pass asks, and there is one a minute

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if not ntfy.ready(self._app.state.settings) or product_mode(self._app) != "personal":
            return None
        who = tenancy.current_tenant()
        if events.somebody_listens():
            self._alone.pop(who, None)
            return None
        if self._monotonic() - self._alone.setdefault(who, self._monotonic()) < ALONE_S:
            return None
        found = await self._waiting(assembled.now_of(self._app))
        return partial(self._send, found) if found else None

    async def _rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        async with self._app.state.store.pool.connection() as conn:
            cur = await conn.execute(sql, params)
            rows = await cur.fetchall() if cur.description else []
            await conn.commit()
            return rows

    async def _waiting(self, now: datetime) -> list[Message]:
        store = Checkins.for_app(self._app)
        calm = await quiet.until(self._app, store, await store.settings(), now) is not None
        tz = zone(device_zone(self._app.state.settings))
        found = [Message(n.kind, n.id, *words.of_notice(n, tz), notice=True)
                 for n in await o.Outbox.for_app(self._app).for_phone(now, most_tries=MOST_TRIES) if not calm or n.kind in THEIR_OWN]
        if not calm:
            unsent = "NOT EXISTS (SELECT 1 FROM phone_sends p WHERE p.kind = %s AND p.ref = x.id::text AND (p.state <> 'failed' OR p.tries >= %s))"
            for ref, text in await self._rows(f"SELECT x.id::text, x.text FROM checkins x WHERE state = 'made' AND made_at > now() - interval '3 minutes' AND {unsent}", ("checkin", MOST_TRIES)):
                found.append(Message("checkin", ref, *words.of_checkin(text)))
            for (ref,) in await self._rows(f"SELECT x.id::text FROM proposals x WHERE state = 'waiting' AND expires_at > now() AND {unsent}", ("approval", MOST_TRIES)):
                found.append(Message("approval", ref, "VoxScribe", words.APPROVAL))
        return found[:AT_ONCE]

    async def _begin(self, m: Message, now: datetime) -> bool:
        if m.notice:
            return await o.Outbox.for_app(self._app).begin(m.ref, o.PHONE, now)
        return bool(await self._rows("INSERT INTO phone_sends AS p (kind, ref, state) VALUES (%s, %s, 'sending') ON CONFLICT (kind, ref) DO UPDATE"
                                     " SET state = 'sending', tries = p.tries + 1, sent_at = now() WHERE p.state = 'failed' AND p.tries < %s RETURNING ref", (m.kind, m.ref, MOST_TRIES)))

    async def _end(self, m: Message, reason: str | None) -> None:
        if m.notice:
            await o.Outbox.for_app(self._app).phone_ended(m.ref, reason, assembled.now_of(self._app))
        else:
            await self._rows("UPDATE phone_sends SET state = %s WHERE kind = %s AND ref = %s", ("failed" if reason else "accepted", m.kind, m.ref))

    async def _send(self, messages: list[Message]) -> None:
        if not (await network_decision(self._app, pool=self._app.state.store.pool)).allowed:
            return
        now = assembled.now_of(self._app)
        window, _ = quiet_hours_policy(self._app)
        soft = in_quiet_hours(window, now.astimezone(zone(device_zone(self._app.state.settings))))
        for m in messages:
            if not await self._begin(m, now):
                continue
            with cause.because(cause.NOTICE, m.ref):
                reason = await ntfy.send(self._app.state.settings, m.title, m.text, soft=soft)
            await self._end(m, reason)
            log.info("phone: kind=%s id=%s outcome=%s", m.kind, m.ref, reason or "accepted")
