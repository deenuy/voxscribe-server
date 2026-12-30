"""The facts of a stretch of days for the screen: one read of the calendar, by the same steps as a spoken answer (route.py)."""
from __future__ import annotations

from app.local.tools import builtin
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext
from app.local.voice.reminder_dialog import _iso_utc
from app.local.week import ranges, route

_NAMED = {"next_7_days": ranges.NEXT_7, "next_week": ranges.NEXT_WEEK, "this_week": ranges.THIS_WEEK}


async def read(app, which: str) -> dict | None:
    """The contract of the week, or None when the calendar cannot be read."""
    span = ranges.named(route._now(app), route._tz(app))[_NAMED[which]]
    outcome = await tool_runtime.call(app, builtin.APPLE_EVENTS, {"start": _iso_utc(span.start), "end": _iso_utc(span.end)}, CallContext(session_id=None, turn_id=None),
                                      lambda valid: route.execute(app, valid))
    if not outcome.executed or not outcome.items or not isinstance(outcome.items[0], route.Read):
        return None
    return route.overview_of(app, outcome.items[0])
