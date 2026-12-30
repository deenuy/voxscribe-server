"""Brings every feed up to date by itself: once a day, and on Thursday evening for the films of Friday.

Every quarter of an hour (app/local/heartbeat/ says when) it looks at when each person's feed was last brought, and brings what is
due. A feed that could not be brought is tried again an hour later, and what was kept before is told meanwhile, with its age.
"""
from __future__ import annotations

import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from app.local import tenancy
from app.local.context import device_zone, zone
from app.local.feeds import movies
from app.local.feeds.items import Items, State

log = logging.getLogger(__name__)

AGAIN_S = 3600.0            # after a try that brought nothing
THURSDAY, EVENING = 3, 18

# name -> (how long its items stay good, what brings it). To add a feed, add a line.
FEEDS: dict[str, tuple[float, Callable[..., Awaitable[int]]]] = {movies.FEED: (movies.TTL_S, movies.refresh)}


def due(state: State, ttl_s: float, now: datetime, tz) -> bool:
    if state.tried_at is not None and (now - state.tried_at).total_seconds() < AGAIN_S:
        return False
    if state.refreshed_at is None or (now - state.refreshed_at).total_seconds() > ttl_s:
        return True
    here = now.astimezone(tz)
    evening = here.replace(hour=EVENING, minute=0, second=0, microsecond=0)
    return here.weekday() == THURSDAY and here >= evening and state.refreshed_at.astimezone(tz) < evening


class Refresher:
    def __init__(self, app) -> None:
        self._app = app

    async def round(self, now: datetime | None = None) -> int:
        """What is due, for each person. How many rows were kept."""
        if not movies.on(self._app):
            return 0
        pool, kept, now = self._app.state.store.pool, 0, now or datetime.now(UTC)
        tz = zone(device_zone(self._app.state.settings))
        for tenant in await pool.provisioner.known_tenants() if pool.enforced else [None]:
            with tenancy.tenant_scope(tenant) if tenant is not None else contextlib.nullcontext():
                store = Items.for_app(self._app)
                for name, (ttl_s, bring) in FEEDS.items():
                    if due(await store.state(name), ttl_s, now, tz):
                        kept += await bring(self._app, now=now)
        return kept


def next_thursday(now: datetime, tz) -> datetime:
    """For a screen: when the films of Friday are brought next."""
    here = now.astimezone(tz)
    at = here.replace(hour=EVENING, minute=0, second=0, microsecond=0) + timedelta(days=(THURSDAY - here.weekday()) % 7)
    return at if at > here else at + timedelta(days=7)
