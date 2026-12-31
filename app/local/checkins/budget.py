"""How often Vox comes by itself, check-ins and nudges counted together (VOX-AGT-025 item 5): four times a day at most, an hour apart.

Only while nudges are switched on (VOXSCRIBE_NUDGES); without them the check-ins keep to their own interval alone. It stands here, below
both, and reads the rows of both. Check-ins get at most half of the day's four, or an hourly greeting would use them up before noon.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from app.local.context import device_zone, zone

A_DAY, APART = 4, timedelta(hours=1)
CHECKINS_A_DAY = 2
ENOUGH, TOO_SOON = "enough_today", "too_soon"

_TOLD = """SELECT count(*) FILTER (WHERE came >= %(day)s), count(*) FILTER (WHERE came >= %(day)s AND checkin), max(came) FROM (
    SELECT made_at AS came, TRUE AS checkin FROM checkins WHERE state <> 'blocked' AND made_at > %(since)s
    UNION ALL SELECT delivered_at, FALSE FROM nudges WHERE NOT sample AND delivered_at > %(since)s) told"""


async def full(app, now: datetime, *, checkin: bool = False) -> str | None:
    """Why nothing more may come now, as a code, or None."""
    settings = getattr(app.state, "settings", None)
    if not getattr(settings, "nudges", False):
        return None
    local = now.astimezone(zone(device_zone(settings)))
    day = datetime.combine(local.date(), time(0), local.tzinfo)
    async with app.state.store.pool.connection() as conn:
        today, checkins, last = await (await conn.execute(_TOLD, {"day": day, "since": min(day, now - APART)})).fetchone()
    if today >= A_DAY or checkin and checkins >= CHECKINS_A_DAY:
        return ENOUGH
    return TOO_SOON if last is not None and now - last < APART else None
