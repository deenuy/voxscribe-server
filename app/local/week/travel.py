"""Travel from home to the in-person entries of a week (VOX-ANS-008 item 5, VOX-TLS-031).

Asked through places.travel_estimate, at most CAP entries an answer, all at once and within BUDGET_S.
What is not back in time, is not ok, or cannot be imported is simply left out: the week is told
without travel and nothing waits for it. No destination, address or route is logged; only counts.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from app.local.week.overview import Ev

log = logging.getLogger("app.local.week.travel")

CAP = 5
BUDGET_S = 1.0


async def estimates(app, events: Sequence[Ev]) -> dict[str, dict]:
    """The estimate from home for each entry that has a place and gets one: id -> {distance_km,
    duration_min}. Empty when there is nothing to ask, routing is not there, or it is too slow."""
    wanted = [e for e in events if e.place and not e.online][:CAP]
    if not wanted:
        return {}
    try:
        # lazy: the places area is not needed for a week
        from app.local.places import (
            travel as places_travel,
        )
    except ImportError:
        return {}
    estimate = getattr(places_travel, "travel_estimate", None)
    if estimate is None:
        return {}

    async def one(ev: Ev) -> tuple[str, dict] | None:
        try:
            out = await estimate(app, ev.place, origin="home", mode="drive", arrive_at=ev.start)
        except Exception as exc:  # noqa: BLE001 - routing that fails is left out, the week goes on
            log.warning("week: travel left out error=%s", type(exc).__name__)
            return None
        if not isinstance(out, dict) or out.get("status") != "ok":
            return None
        distance, minutes = out.get("distance_km"), out.get("duration_min")
        if distance is None or minutes is None:
            return None
        return ev.id, {"distance_km": float(distance), "duration_min": int(minutes)}

    try:
        found = await asyncio.wait_for(asyncio.gather(*(one(e) for e in wanted)), BUDGET_S)
    except asyncio.TimeoutError:
        log.info("week: travel over its budget count=%d", len(wanted))
        return {}
    return dict(pair for pair in found if pair)


__all__ = ["BUDGET_S", "CAP", "estimates"]
