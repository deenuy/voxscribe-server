"""A reminder or timer that comes due for a client elsewhere (VOX-TLS-008, VOX-RPL-013).

Set from a client, it must reach that client: the engine's own speaker may be in another room. The
due-item scheduler asks ClientLines whose session made the item. For a client's, nothing is said
here: the line is owed, and the event `reminder.line` (identifiers only) says that it can be
fetched. The client claims it once and say_line() has the gate decide it, with its records in the
ledger `due:<id>` as for a line the engine says itself. A line nobody fetched is given with the first reply of the
tenant's next session (owed_lines()).
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import datetime, timedelta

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
    return await _decided_line(app, item.id, due_lines.line(item, now=now, how=how), neutral)


async def _decided_line(app, item_id: str, line: str, neutral: str | None) -> Sentence | None:
    """The line, decided by the gate and on record; None when nothing of it may be said."""
    gate = TurnGate(CorePolicyGate(session_policy(app)))
    text, decision, category = choose_line(gate, line, neutral)
    await PostgresSessionStore(app).record_initiated(item_id, gate.events, decision=decision,
                                                     category=category)
    log.info("due: line id=%s decision=%s", item_id, decision)
    if text is None:
        return None
    return Sentence(text, DECISION_PASS if decision == "pass" else DECISION_REPLACE, category)


async def say_line(app, store: rs.ReminderStore, item: rs.Item, now: datetime) -> Sentence | None:
    """The line of a due item a client has just claimed (ReminderStore.claim_line)."""
    late = item.fired_at is not None and now - item.fired_at > DUE_NOW
    how = due_lines.MISSED if item.missed else due_lines.OWED if late else due_lines.DUE
    sentence = await _decided(app, item, now, how)
    if sentence is not None:
        await store.mark_spoken(item.id)
    return sentence


async def owed_lines(app, store, now: datetime, window: timedelta) -> AsyncIterator[Sentence]:
    """The lines owed to the tenant in scope, each taken once, then that a brief is ready."""
    for item in await store.claim_owed(now - window):
        sentence = await _decided(app, item, now, due_lines.OWED)
        if sentence is not None:
            yield sentence
            await store.mark_spoken(item.id)
    also = getattr(getattr(app.state, "due_scheduler", None), "also", None)
    greeting = await also.greeting() if also is not None else None
    if greeting is not None and (said := await _decided_line(app, *greeting, None)) is not None:
        yield said
