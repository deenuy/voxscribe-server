"""Whether a nudge may come now (VOX-AGT-025 items 4 and 5). The first reason against it, as a code, the cheapest question first.

What the engine knows: the calendar, quiet hours, days off, the mood, a conversation with Vox, a recording. What only the person's Mac knows
(locked, away, another app has the microphone) it answers itself when it is asked to speak (schedule.py). A shared screen is known to nobody
here, so what appears by itself on the Mac names no entry, no promise and nobody.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from app.local.checkins import budget, quiet
from app.local.checkins.store import Checkins
from app.local.chief_of_staff.triage import Event
from app.local.context import device_zone, zone
from app.local.moods import service as moods
from app.local.nudges import detectors
from app.local.nudges import store as s
from app.local.occasions.tell import recording
from app.local.voice import replying
from app.local.voice.reminder_dialog import in_quiet_hours, quiet_hours_policy

TALKED = timedelta(minutes=2)           # a conversation with Vox, spoken or written, is over after this
SOONER = "something_sooner"


async def closed(app, now: datetime) -> str | None:
    """Why nothing at all may come now, whatever it is about."""
    book = Checkins.for_app(app)
    if await quiet.until(app, book, await book.settings(), now) is not None:
        return "quiet_day"
    window, _ = quiet_hours_policy(app)
    if in_quiet_hours(window, now.astimezone(zone(device_zone(getattr(app.state, "settings", None))))):
        return "quiet_hours"
    if not (await moods.for_checkin(app)).enabled:
        return "mood"
    if not await replying.quiet(app, for_s=TALKED.total_seconds(), at_most_s=0) or await book.talked_since(now - TALKED):
        return "talking"
    if await recording(app):
        return "recording"
    return None


async def held(app, n: s.Nudge, others: Sequence[s.Nudge], events: Sequence[Event], now: datetime) -> str | None:
    """Why this one may not. `others` wait too: what comes within the hour and matters more is not pushed away by it."""
    if (why := detectors.running(events, now, (n.payload.get("entry") or "",))) is not None:
        return why
    if n.kind not in s.TIMELY:
        hours, local = await Checkins.for_app(app).settings(), now.astimezone(zone(device_zone(getattr(app.state, "settings", None))))
        if not hours.from_hour <= local.hour < hours.to_hour:
            return "outside_hours"
    if n.kind == s.LEAVE or n.payload.get("again"):         # it cannot wait, or the person asked to hear it again
        return None
    if any(o.kind == s.MEETING and o.priority > n.priority and now < o.deliver_after <= now + budget.APART for o in others):
        return SOONER
    return await budget.full(app, now)
