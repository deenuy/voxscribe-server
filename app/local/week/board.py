"""The facts of a stretch of days for the screen: one read of the calendar, by the same steps as a spoken answer (route.py)."""
from __future__ import annotations

import logging
from datetime import datetime

from app.local.tools import apple, builtin
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext
from app.local.voice.apple_dialog import UNSAYABLE, AppleDialog
from app.local.voice.reminder_dialog import _iso_utc
from app.local.week import ranges, route, speech

log = logging.getLogger(__name__)
_LATE_SHOWN = 3
_NAMED = {"next_7_days": ranges.NEXT_7, "next_week": ranges.NEXT_WEEK, "this_week": ranges.THIS_WEEK}


async def read(app, which: str) -> dict | None:
    """The contract of the week, or None when the calendar cannot be read."""
    span = ranges.named(route._now(app), route._tz(app))[_NAMED[which]]
    outcome = await tool_runtime.call(app, builtin.APPLE_EVENTS, {"start": _iso_utc(span.start), "end": _iso_utc(span.end)}, CallContext(session_id=None, turn_id=None),
                                      lambda valid: route.execute(app, valid))
    if not outcome.executed or not outcome.items or not isinstance(outcome.items[0], route.Read):
        return None
    return {**route.overview_of(app, outcome.items[0]), "late": await _late(app)}


async def _late(app) -> dict | None:
    """The open reminders whose time is over: how many, and the newest of them. None when they cannot be read, which is not the same as none."""
    now, tz = route._now(app), route._tz(app)
    dialog = AppleDialog(app)
    try:
        found = await apple.executor(app, builtin.APPLE_REMINDERS)({})
    except Exception:  # noqa: BLE001 - said on the card, the rest of the week stays
        log.warning("week: late reminders not read")
        return None
    rows = []
    for row in found.items:
        if row.due is None:
            continue
        timed = isinstance(row.due, datetime)
        if row.due < now if timed else row.due < now.astimezone(tz).date():
            text = (row.title or "").strip() or speech.NO_TITLE
            rows.append({"id": f"apple:{row.id}", "title": text if dialog.speakable(f"At noon, {text}.") else UNSAYABLE,
                         "due": row.due.astimezone(tz).isoformat() if timed else row.due.isoformat()})
    rows.sort(key=lambda r: r["due"], reverse=True)
    return {"count": len(rows), "items": rows[:_LATE_SHOWN]}
