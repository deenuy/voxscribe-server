"""The tables of the ledger (migration 039): single calls, daily sums and limits. The caller is in the tenant's scope.

A single call is written once, never changed, and removed when it is too old; its day is summed up first.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import astuple, fields
from datetime import datetime
from typing import Any

from app.local.context import zone as known_zone
from app.local.usage.meter import Row

FIELDS = tuple(f.name for f in fields(Row))
_COLUMNS = ", ".join(FIELDS)
# What a day is summed up by, and what is summed. Both tables have these columns.
BY = ("tenant", "provider", "model", "feature", "kind", "own_machine", "currency")
SUMS = ("calls", "failed", "stopped", "refused", "estimated_calls", "unpriced_calls", "tokens_in", "tokens_out",
        "tokens_cached", "duration_ms", "cost_micros")
_SUM_OF = {
    "calls": "count(*) FILTER (WHERE status <> 'refused')",
    "failed": "count(*) FILTER (WHERE status = 'failed')",
    "stopped": "count(*) FILTER (WHERE status = 'stopped')",
    "refused": "count(*) FILTER (WHERE status = 'refused')",
    "estimated_calls": "count(*) FILTER (WHERE estimated)",
    "unpriced_calls": "count(*) FILTER (WHERE cost_micros IS NULL)",
    "tokens_in": "coalesce(sum(tokens_in), 0)::bigint",
    "tokens_out": "coalesce(sum(tokens_out), 0)::bigint",
    "tokens_cached": "coalesce(sum(tokens_cached), 0)::bigint",
    "duration_ms": "coalesce(sum(duration_ms), 0)::bigint",
    "cost_micros": "coalesce(sum(cost_micros), 0)::bigint",
}
_GROUPS = "tenant, provider, model, feature, kind, own_machine, coalesce(currency, '')"
DAY_FIELDS = ("day", *BY, *SUMS)
# What a file for the person holds: everything but the key of their own data, which says nothing to them.
CALL_COLUMNS = tuple(n for n in FIELDS if n != "tenant")
DAY_COLUMNS = tuple(n for n in DAY_FIELDS if n != "tenant")
_DAYS = (f"SELECT (at AT TIME ZONE %(zone)s)::date AS day, tenant, provider, model, feature, kind, own_machine,"
         f" coalesce(currency, '') AS currency, {', '.join(f'{_SUM_OF[n]} AS {n}' for n in SUMS)}")


async def add(pool, batch: Sequence[Row]) -> None:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.executemany(f"INSERT INTO ai_usage ({_COLUMNS}) VALUES ({', '.join(['%s'] * len(FIELDS))})"
                                  " ON CONFLICT (id) DO NOTHING", [astuple(row) for row in batch])
        await conn.commit()


async def zone(conn, fallback: str) -> str:
    """The time zone the person's days are cut in: the one in their profile, else the machine's."""
    row = await (await conn.execute("SELECT time_zone FROM user_profile")).fetchone()
    name = row[0] if row is not None else None
    return name if name and known_zone(name).key == name else fallback


async def newest(conn, *, limit: int, before: tuple[datetime, str] | None = None, feature: str | None = None,
                 status: str | None = None) -> list[Row]:
    rows = await (await conn.execute(
        f"SELECT {_COLUMNS} FROM ai_usage WHERE (%(at)s::timestamptz IS NULL OR (at, id) < (%(at)s, %(id)s::uuid))"
        " AND (%(feature)s::text IS NULL OR feature = %(feature)s) AND (%(status)s::text IS NULL OR status = %(status)s)"
        " ORDER BY at DESC, id DESC LIMIT %(limit)s",
        {"at": before[0] if before else None, "id": before[1] if before else None, "feature": feature, "status": status,
         "limit": limit})).fetchall()
    return [Row(**{**dict(zip(FIELDS, row, strict=True)), "id": str(row[0])}) for row in rows]


# ── limits ───────────────────────────────────────────────────────────────────


async def limits(conn) -> list[tuple]:
    return await (await conn.execute(
        "SELECT nullif(feature, ''), period, measure, amount, currency, on_reach FROM ai_usage_limits"
        " ORDER BY feature <> '', feature, period, measure")).fetchall()


async def set_limits(conn, tenant: str | None, wanted: Sequence[tuple]) -> None:
    """These limits and no others."""
    async with conn.transaction():
        await conn.execute("DELETE FROM ai_usage_limits")
        for feature, period, measure, amount, currency, on_reach in wanted:
            await conn.execute(
                "INSERT INTO ai_usage_limits (tenant, feature, period, measure, amount, currency, on_reach)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)", (tenant, feature or "", period, measure, amount, currency, on_reach))


async def used(conn, since: datetime, *, feature: str | None, currency: str | None) -> int:
    """Tokens since then, or money in that currency when one is named."""
    what = "cost_micros" if currency else "tokens_in + tokens_out"
    row = await (await conn.execute(
        f"SELECT coalesce(sum({what}), 0)::bigint FROM ai_usage WHERE at >= %(since)s"
        " AND (%(feature)s::text IS NULL OR feature = %(feature)s) AND (%(currency)s::text IS NULL OR currency = %(currency)s)",
        {"since": since, "feature": feature, "currency": currency})).fetchone()
    return row[0]


# ── age ──────────────────────────────────────────────────────────────────────


async def sweep(conn, *, days: int, sums_days: int, fallback_zone: str) -> int:
    """Sum up each whole day that is past the age limit, remove its calls, and remove sums past their own limit.
    One statement does the first two, so a call is in one of the tables at any time and in both at none."""
    asked = {"zone": await zone(conn, fallback_zone), "days": days}
    adds = ", ".join(f"{n} = ai_usage_days.{n} + excluded.{n}" for n in SUMS)
    async with conn.transaction():
        [(gone,)] = await (await conn.execute(
            "WITH gone AS (DELETE FROM ai_usage"
            " WHERE at < ((now() AT TIME ZONE %(zone)s)::date - %(days)s)::timestamp AT TIME ZONE %(zone)s RETURNING *),"
            f" kept AS (INSERT INTO ai_usage_days ({', '.join(DAY_FIELDS)}) {_DAYS} FROM gone GROUP BY 1, {_GROUPS}"
            f" ON CONFLICT (day, provider, model, feature, kind, own_machine, currency) DO UPDATE SET {adds} RETURNING 1)"
            " SELECT count(*) FROM gone", asked)).fetchall()
        old = await conn.execute("DELETE FROM ai_usage_days WHERE day < (now() AT TIME ZONE %(zone)s)::date - %(sums)s",
                                 {**asked, "sums": sums_days})
    return gone + old.rowcount


# ── export ───────────────────────────────────────────────────────────────────


async def calls(conn, since: datetime | None, until: datetime, page: int = 500) -> AsyncIterator[list[tuple]]:
    async with conn.cursor(name="usage_calls") as cur:
        await cur.execute(f"SELECT {', '.join(CALL_COLUMNS)} FROM ai_usage WHERE (%s::timestamptz IS NULL OR at >= %s) AND at < %s"
                          " ORDER BY at, id", (since, since, until))
        while rows := await cur.fetchmany(page):
            yield rows


async def day_sums(conn, since: datetime | None, until: datetime, zone_name: str, page: int = 500) -> AsyncIterator[list[tuple]]:
    """Every day's sums: those of the days whose calls are gone, and those of the calls that are still there."""
    async with conn.cursor(name="usage_days") as cur:
        await cur.execute(
            f"SELECT {', '.join(DAY_COLUMNS)} FROM (SELECT {', '.join(DAY_FIELDS)} FROM ai_usage_days"
            " WHERE %(since)s::timestamptz IS NULL OR day >= (%(since)s::timestamptz AT TIME ZONE %(zone)s)::date"
            f" UNION ALL ({_DAYS} FROM ai_usage WHERE (%(since)s::timestamptz IS NULL OR at >= %(since)s) AND at < %(until)s"
            f" GROUP BY 1, {_GROUPS})) d ORDER BY day, feature, provider, model, kind",
            {"since": since, "until": until, "zone": zone_name})
        while rows := await cur.fetchmany(page):
            yield rows


async def grouped(conn, by: str, since: datetime, until: datetime, currency: str, zone_name: str) -> list[dict[str, Any]]:
    """The figures of the calls between two moments, for each value of `by` (SQL of this package, never of a caller)."""
    figures = {**_SUM_OF,
               # Money is only added up in one currency. A call in another has no price that fits in the sum.
               "cost_micros": "coalesce(sum(cost_micros) FILTER (WHERE currency IS NULL OR currency = %(currency)s), 0)::bigint",
               "unpriced_calls": "count(*) FILTER (WHERE cost_micros IS NULL OR currency <> %(currency)s)",
               "priced_calls": "count(*) FILTER (WHERE status <> 'refused' AND cost_micros IS NOT NULL"
                               " AND (currency IS NULL OR currency = %(currency)s))",
               "estimated_tokens": "coalesce(sum(tokens_in + tokens_out) FILTER (WHERE estimated), 0)::bigint",
               "own_machine_ms": "coalesce(sum(duration_ms) FILTER (WHERE own_machine), 0)::bigint",
               "typical_ms": "(percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) FILTER (WHERE status = 'ok' AND {timed}))::int",
               "slow_ms": "(percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) FILTER (WHERE status = 'ok' AND {timed}))::int"}
    # For everything together only written answers are timed: an embedding takes a moment and there are many.
    timed = "kind = 'chat'" if by == "true" else "true"
    cur = await conn.execute(
        f"SELECT {by}, " + ", ".join(f"{sql.replace('{timed}', timed)} AS {name}" for name, sql in figures.items())
        + " FROM ai_usage WHERE at >= %(since)s AND at < %(until)s GROUP BY " + ", ".join(str(n + 1) for n in range(by.count(",") + 1))
        + " ORDER BY 1", {"since": since, "until": until, "currency": currency, "zone": zone_name})
    names = [c.name for c in cur.description]
    return [dict(zip(names, row, strict=True)) for row in await cur.fetchall()]
