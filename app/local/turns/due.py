"""A reminder or timer that comes due for a client elsewhere (VOX-TLS-008, VOX-RPL-013).

Set from a client, it must reach that client: the engine's own speaker may be in another room. The
due-item scheduler asks ClientLines whose session made the item. For a client's, nothing is said
here: the line is owed, and the event `reminder.line` (identifiers only) says that it can be
fetched. The client claims it once and say_line() has the gate decide it, with its records in the
ledger `due:<id>` as for a line the engine says itself. A line nobody fetched is given with the first reply of the
tenant's next session (owed_lines()).

Fetched is not said. The line goes out with the identifier of its notification (app/local/outbox/), and the client
reports the end of it, or that it was cut short, to POST /v1/notifications/{id}/receipts.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime, timedelta

from app.local.outbox import store as o
from app.local.turns.text_reply import DECISION_PASS, DECISION_REPLACE, Sentence
from app.local.voice import due_lines
from app.local.voice import reminder_store as rs
from app.local.voice.adapters.gate_policy import (
    CorePolicyGate,
    TurnGate,
    choose_line,
    session_policy,
)
from app.local.voice.adapters.scope import scoped_pool
from app.local.voice.adapters.store_postgres import PostgresSessionStore

log = logging.getLogger("app.local.turns.due")

# What a session of a client elsewhere has as its device (meetings.device).
CLIENT_DEVICE = "voice-client"
# Past this the line says "Earlier, ..." instead of announcing the item as due now.
DUE_NOW = timedelta(seconds=60)


class ClientLines:
    """What the due-item scheduler asks about clients."""

    def __init__(self, app) -> None:
        self._app = app

    async def session_of(self, item_id: str) -> str | None:
        """The client session that set this item; None when it was not set from a client."""
        try:
            async with scoped_pool(self._app).connection() as conn:
                row = await (await conn.execute(
                    "SELECT m.id FROM reminders r JOIN meetings m ON m.id = r.created_session_id"
                    " WHERE r.id = %s AND m.device = %s", (item_id, CLIENT_DEVICE))).fetchone()
        except Exception:  # noqa: BLE001 - the item is then delivered as any other
            log.exception("due: the session of an item was not read id=%s", item_id)
            return None
        return row[0] if row else None


async def _decided(app, item: rs.Item, now: datetime, how: str) -> Sentence | None:
    neutral = due_lines.neutral(item, now=now, how=how) if item.kind == rs.KIND_REMINDER else None
    return await decided_line(app, item.id, due_lines.line(item, now=now, how=how), neutral)


async def decided_line(app, item_id: str, line: str, neutral: str | None) -> Sentence | None:
    """The line, decided by the gate and on record; None when nothing of it may be said."""
    gate = TurnGate(CorePolicyGate(session_policy(app)))
    text, decision, category = choose_line(gate, line, neutral)
    await PostgresSessionStore(app).record_initiated(item_id, gate.events, decision=decision,
                                                     category=category)
    log.info("due: line id=%s decision=%s", item_id, decision)
    if text is None:
        return None
    return Sentence(text, DECISION_PASS if decision == "pass" else DECISION_REPLACE, category)


async def _given(app, store, kind: str, ref: str, now: datetime) -> tuple[bool, str | None]:
    """(may the line go out, its notification). One that went out before and was never reported on does not: it is on
    the screen. A row from before there was an outbox, or of another product, is marked spoken here, as it was then."""
    outbox = o.Outbox.for_app(app)
    notice = await outbox.about(kind, ref)
    if notice is None:
        if kind != o.BRIEF:
            await store.mark_spoken(ref)
        return True, None
    return await outbox.give(notice.id, now), notice.id


async def say_line(app, store: rs.ReminderStore, item: rs.Item, now: datetime) -> tuple[Sentence | None, str | None]:
    """The line of a due item a client has just claimed (ReminderStore.claim_line), and its notification."""
    late = item.fired_at is not None and now - item.fired_at > DUE_NOW
    how = due_lines.MISSED if item.missed else due_lines.OWED if late else due_lines.DUE
    sentence = await _decided(app, item, now, how)
    if sentence is None:
        return None, None
    may, notice_id = await _given(app, store, item.kind, item.id, now)
    return (sentence, notice_id) if may else (None, None)


async def owed_lines(app, store, now: datetime, window: timedelta) -> AsyncIterator[Sentence]:
    """The lines owed to the tenant in scope, each taken once, then that a brief is ready; each with its notification."""
    for item in await store.claim_owed(now - window):
        sentence = await _decided(app, item, now, due_lines.OWED)
        if sentence is not None:
            may, notice_id = await _given(app, store, item.kind, item.id, now)
            if may:
                yield replace(sentence, told=notice_id)
    also = getattr(getattr(app.state, "due_scheduler", None), "also", None)
    greeting = await also.greeting() if also is not None else None
    if greeting is not None and (said := await decided_line(app, *greeting, None)) is not None:
        may, notice_id = await _given(app, store, o.BRIEF, greeting[0], now)
        if may:
            yield replace(said, told=notice_id)
