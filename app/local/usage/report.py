"""The figures of a period, as the dashboard reads them. Every figure is worked out here and none in an app."""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from app.local.context import zone as zone_of
from app.local.usage import store
from app.local.usage.features import FEATURES
from app.local.usage.limits import begun

Period = Literal["24h", "7d", "30d", "month"]
_DAYS = {"7d": 7, "30d": 30}
_DAY = "(at AT TIME ZONE %(zone)s)::date"


@dataclass(frozen=True)
class Span:
    """A period and the one before it, which is as long: today so far is not compared with a whole day."""

    since: datetime
    until: datetime
    before_since: datetime
    before_until: datetime


def _a_month_earlier(at: datetime) -> datetime:
    year, month = (at.year, at.month - 1) if at.month > 1 else (at.year - 1, 12)
    return at.replace(year=year, month=month, day=min(at.day, calendar.monthrange(year, month)[1]))


def span(period: Period, at: datetime, zone: str) -> Span:
    """24h is the last 24 hours. The others are whole days of the person's calendar, up to now: today and the days
    before it, or this month."""
    if period == "24h":
        day = timedelta(hours=24)
        return Span(at - day, at, at - 2 * day, at - day)
    here = at.astimezone(zone_of(zone))
    today, _ = begun("day", at, zone)
    if period == "month":
        first, _ = begun("month", at, zone)
        return Span(first, here, _a_month_earlier(first), _a_month_earlier(here))
    days = timedelta(days=_DAYS[period])
    since = today - days + timedelta(days=1)
    return Span(since, here, since - days, here - days)


def _figures(row: dict[str, Any], currency: str) -> dict[str, Any]:
    tokens = row["tokens_in"] + row["tokens_out"]
    # Nothing was used: 0 is true. Something was, and no price is known for any of it: 0 would be a lie.
    known = row["priced_calls"] or not row["unpriced_calls"]
    return {
        "calls": row["calls"], "failed": row["failed"], "stopped": row["stopped"], "refused": row["refused"],
        "tokensIn": row["tokens_in"], "tokensOut": row["tokens_out"], "tokensCached": row["tokens_cached"],
        "estimatedShare": round(row["estimated_tokens"] / tokens, 4) if tokens else 0.0,
        "modelSeconds": round(row["duration_ms"] / 1000, 1), "ownMachineSeconds": round(row["own_machine_ms"] / 1000, 1),
        "typicalMs": row["typical_ms"], "slowMs": row["slow_ms"],
        "costMicros": row["cost_micros"] if known else None, "currency": currency, "unpricedCalls": row["unpriced_calls"],
    }


_NOTHING = dict.fromkeys((*store.SUMS, "estimated_tokens", "own_machine_ms", "priced_calls"), 0) | {"typical_ms": None, "slow_ms": None}


def _change(now: float | None, before: float | None) -> float | None:
    """The change in percent; None when there is nothing to compare with."""
    return round((now - before) / before * 100, 1) if before and now is not None else None


async def read(conn, *, period: Period, at: datetime, zone: str, currency: str) -> dict[str, Any]:
    over = span(period, at, zone)

    async def by(what: str, since: datetime = over.since, until: datetime = over.until) -> list[tuple[list, dict]]:
        found = await store.grouped(conn, what, since, until, currency, zone)
        width = what.count(",") + 1 if what != _DAY else 1
        return [(list(row.values())[:width], _figures(row, currency)) for row in found]

    def biggest(rows: list[dict]) -> list[dict]:
        return sorted(rows, key=lambda r: (-(r["tokensIn"] + r["tokensOut"]), -r["calls"]))

    whole = await by("true")
    earlier = await by("true", over.before_since, over.before_until)
    totals = whole[0][1] if whole else _figures(_NOTHING, currency)
    before = earlier[0][1] if earlier else _figures(_NOTHING, currency)
    days = {key[0]: figures for key, figures in await by(_DAY)}
    first, last = (x.astimezone(zone_of(zone)).date() for x in (over.since, over.until))
    failures = await (await conn.execute(
        "SELECT coalesce(error_code, 'error'), count(*) FROM ai_usage WHERE status = 'failed' AND at >= %s AND at < %s"
        " GROUP BY 1 ORDER BY 2 DESC, 1", (over.since, over.until))).fetchall()
    return {
        "from": over.since, "to": over.until, "comparedFrom": over.before_since, "comparedTo": over.before_until,
        "totals": totals, "before": before,
        "change": {name: _change(now, then) for name, now, then in (
            ("tokens", totals["tokensIn"] + totals["tokensOut"], before["tokensIn"] + before["tokensOut"]),
            ("calls", totals["calls"], before["calls"]), ("modelSeconds", totals["modelSeconds"], before["modelSeconds"]),
            ("cost", totals["costMicros"], before["costMicros"]))},
        "byDay": [{"day": day, **days.get(day, _figures(_NOTHING, currency))}
                  for day in (first + timedelta(days=n) for n in range((last - first).days + 1))],
        "byFeature": biggest([{"feature": k[0], "label": FEATURES.get(k[0], FEATURES["other"]), **f} for k, f in await by("feature")]),
        "byModel": biggest([{"provider": k[0], "model": k[1], "ownMachine": k[2], "kind": k[3], **f}
                            for k, f in await by("provider, model, own_machine, kind")]),
        "byProvider": biggest([{"provider": k[0], "ownMachine": k[1], **f} for k, f in await by("provider, own_machine")]),
        "failures": [{"code": code, "calls": calls} for code, calls in failures],
    }

