"""The person's own limits: so many tokens or so much money a day or a month, for everything or for one feature.

A limit counts all use. At 80 percent the app says so. Past it, a limit set to "stop" refuses a model outside the
owner's own machine; a model on it is never refused, so for those a limit only warns.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from app.local.context import zone as zone_of
from app.local.usage import store

NEAR = 0.8
Period = Literal["day", "month"]
Measure = Literal["tokens", "money"]
OnReach = Literal["warn", "stop"]


def now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Limit:
    feature: str | None             # None: everything
    period: Period
    measure: Measure
    amount: int                     # tokens, or millionths of the currency
    currency: str | None            # for money
    on_reach: OnReach


@dataclass(frozen=True)
class Standing:
    limit: Limit
    used: int
    since: datetime
    until: datetime

    @property
    def state(self) -> Literal["ok", "near", "over"]:
        return "over" if self.used >= self.limit.amount else "near" if self.used >= NEAR * self.limit.amount else "ok"

    def stops(self, feature: str) -> bool:
        return self.state == "over" and self.limit.on_reach == "stop" and self.limit.feature in (None, feature)


def begun(period: Period, at: datetime, zone: str) -> tuple[datetime, datetime]:
    """When the person's day or month began, and when the next one does."""
    here = at.astimezone(zone_of(zone)).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    if period == "day":
        # Counted in days of the calendar, not in 24 hours: a day in which the clock changes has 23 or 25.
        return here, here + timedelta(days=1)
    first = here.replace(day=1)
    return first, (first + timedelta(days=32)).replace(day=1)


async def standing(conn, fallback_zone: str, at: datetime | None = None) -> list[Standing]:
    """Every limit of the person in scope and how far it is used."""
    kept = [Limit(*row) for row in await store.limits(conn)]
    if not kept:
        return []
    zone, out = await store.zone(conn, fallback_zone), []
    for limit in kept:
        since, until = begun(limit.period, at or now(), zone)
        out.append(Standing(limit, await store.used(conn, since, feature=limit.feature, currency=limit.currency), since, until))
    return out
