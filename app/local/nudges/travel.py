"""The drive from home to one of the saved places, for "time to leave". The one way to it, so that nudges know nothing of maps.

It asks `travel_estimate` (app/local/places/travel.py), which counts against the limits that it shares with everything else, and it is imported
when it is wanted: an engine without it has no drive, and then nothing is said about leaving. What Google says (the minutes) is held in memory
for the day and is in no row, as its rules ask; the time to leave, which the engine works out, is kept.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.local import tenancy
from app.local.places.saved import SavedPlace

log = logging.getLogger("app.local.nudges.travel")

OLD = timedelta(hours=12)


@dataclass(frozen=True)
class Drive:
    minutes: int
    url: str | None
    at: datetime


def there() -> bool:
    """Whether this engine can work a way out at all. Asking costs nothing."""
    try:
        from app.local.places.travel import travel_estimate  # noqa: F401 - lazy: not every engine has it
    except ImportError:
        return False
    return True


async def ask(app, place: SavedPlace, arrive_at: datetime, now: datetime) -> Drive | None:
    """One question to Google. None when there is no answer with a time in it; the reason is a code in the log."""
    from app.local.places.travel import travel_estimate

    try:
        got = await travel_estimate(app, place.label, arrive_at=arrive_at)
    except Exception as exc:  # noqa: BLE001 - without the drive there is no nudge, and nothing else is lost
        log.warning("nudges: the drive was not worked out error=%s", type(exc).__name__)
        return None
    takes, status = got.get("duration_min"), got.get("status")
    if status != "ok" or not isinstance(takes, int) or takes <= 0:
        log.info("nudges: no drive status=%s", status)
        return None
    return Drive(takes, (got.get("destination") or {}).get("maps_url"), now)


def _held(app) -> dict:
    found = getattr(app.state, "nudge_drives", None)
    if found is None:
        found = app.state.nudge_drives = {}
    return found


def hold(app, key: str, drive: Drive) -> None:
    held = _held(app)
    for old in [k for k, d in held.items() if drive.at - d.at > OLD]:
        del held[old]
    held[tenancy.current_tenant(), key] = drive


def held(app, key: str) -> Drive | None:
    return _held(app).get((tenancy.current_tenant(), key))
