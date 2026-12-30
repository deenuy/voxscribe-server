"""Travel for a week (VOX-ANS-008 item 5, VOX-TLS-031).

Two kinds of trip are asked through places.travel_estimate, in the background:
- from home to an in-person entry, for its leave-by time (at most CAP entries);
- from the first entry's place to the second's, for two in-person entries in a row that are close
  together (at most PAIRS pairs). A pair that cannot be made in the gap between them is a travel clash.

Nothing waits for a trip before the answer is spoken. A finished trip is kept for CACHE_S, under a hash of
its places, so a later answer can use it. The chat waits a little for the trips it asks for; voice says
a trip only when it is already known. No place, address or route is logged, only counts.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Sequence
from datetime import datetime, timedelta

from app.local.week.overview import Ev

log = logging.getLogger("app.local.week.travel")

CAP = 5                      # trips from home an answer asks for
PAIRS = 2                    # trips between two entries an answer asks for
PAIR_GAP = timedelta(hours=3)
TRIP_S = 20.0                # one background trip is given up after this
CHAT_BUDGET_S = 8.0          # the chat waits this long for the trips, at most
CACHE_S = 900.0
MAX_KEPT = 200

_kept: dict[tuple, tuple[float, dict]] = {}


def _hash(place: str | None) -> str:
    return hashlib.sha256((place or "").casefold().encode()).hexdigest()[:16]


def home_key(ev: Ev) -> tuple:
    return ("home", ev.id, _hash(ev.place), ev.start.isoformat())


def pair_key(a: Ev, b: Ev) -> tuple:
    return ("pair", a.id, b.id, _hash(a.place), _hash(b.place), b.start.isoformat())


def _timed(ev: Ev) -> bool:
    return isinstance(ev.start, datetime) and isinstance(ev.end, datetime)


def wanted(events: Sequence[Ev]) -> tuple[list[Ev], list[tuple[Ev, Ev]]]:
    """The in-person entries to ask home for, and the pairs of neighbours to ask about."""
    home = [e for e in events if e.kind == "in_person" and _timed(e)][:CAP]
    timed = sorted((e for e in events if _timed(e)), key=lambda e: e.start)
    pairs: list[tuple[Ev, Ev]] = []
    for a, b in zip(timed, timed[1:], strict=False):
        if len(pairs) == PAIRS:
            break
        if a.kind != "in_person" or b.kind != "in_person" or b.start < a.end or b.start - a.end > PAIR_GAP:
            continue
        pairs.append((a, b))
    return home, pairs


def _fresh(key: tuple) -> dict | None:
    kept = _kept.get(key)
    if kept is None or time.monotonic() - kept[0] > CACHE_S:
        return None
    return kept[1]


def _store(key: tuple, value: dict) -> None:
    _kept[key] = (time.monotonic(), value)
    if len(_kept) > MAX_KEPT:
        for old in sorted(_kept, key=lambda k: _kept[k][0])[: len(_kept) - MAX_KEPT]:
            del _kept[old]


async def _ask(estimate, app, destination: str, origin: str, arrive_at: datetime) -> dict | None:
    """One trip, or None when it is not ok, not in time, or fails. Counts are logged, not places."""
    try:
        out = await asyncio.wait_for(
            estimate(app, destination, origin=origin, mode="drive", arrive_at=arrive_at), TRIP_S)
    except Exception as exc:  # noqa: BLE001 - a trip that fails is left out, the week goes on
        log.warning("week: travel left out error=%s", type(exc).__name__)
        return None
    if not isinstance(out, dict) or out.get("status") != "ok":
        return None
    distance, minutes = out.get("distance_km"), out.get("duration_min")
    if distance is None or minutes is None:
        return None
    return {"distance_km": float(distance), "duration_min": int(minutes)}


async def _run(estimate, app, key: tuple, destination: str, origin: str, arrive_at: datetime) -> None:
    got = await _ask(estimate, app, destination, origin, arrive_at)
    if got is not None:
        _store(key, got)


def begin(app, events: Sequence[Ev]) -> list[asyncio.Task]:
    """Starts the trips that are not known yet, and returns their tasks. Nothing here waits."""
    home, pairs = wanted(events)
    if not home and not pairs:
        return []
    try:
        # lazy: the places area is not needed for a week that has no places
        from app.local.places import travel as places_travel
    except ImportError:
        return []
    estimate = getattr(places_travel, "travel_estimate", None)
    if estimate is None:
        return []
    tasks: list[asyncio.Task] = []
    for ev in home:
        key = home_key(ev)
        if _fresh(key) is None:
            tasks.append(asyncio.ensure_future(_run(estimate, app, key, ev.place, "home", ev.start)))
    for a, b in pairs:
        key = pair_key(a, b)
        if _fresh(key) is None:
            tasks.append(asyncio.ensure_future(_run(estimate, app, key, b.place, a.place, b.start)))
    log.info("week: travel asked home=%d pairs=%d", len(home), len(pairs))
    return tasks


def known(events: Sequence[Ev]) -> tuple[dict[str, dict], dict[tuple[str, str], dict]]:
    """The trips already known for these entries: (home by entry id, between by pair of ids)."""
    home, pairs = wanted(events)
    from_home = {ev.id: got for ev in home if (got := _fresh(home_key(ev))) is not None}
    between = {(a.id, b.id): got for a, b in pairs if (got := _fresh(pair_key(a, b))) is not None}
    return from_home, between


async def wait(tasks: Sequence[asyncio.Task], budget: float = CHAT_BUDGET_S) -> None:
    """Waits for the trips a little while. Those not back by then are left out, and cancelled."""
    if not tasks:
        return
    _, pending = await asyncio.wait(tasks, timeout=budget)
    for task in pending:
        task.cancel()


__all__ = ["CAP", "CHAT_BUDGET_S", "PAIRS", "begin", "known", "wait", "wanted"]
