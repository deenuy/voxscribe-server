"""The engine's own trace records (VOX-OBS-010): written once, read by the app, bounded by age and size.

The caller is in the tenant's scope; the pool decides whose schema this is.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from psycopg.types.json import Jsonb

from app.local.observability.spans import Span

_FIELDS = ("trace_id", "span_id", "tenant", "parent_span_id", "run_id", "name", "kind", "started_at", "duration_ms",
           "status", "attributes")
_COLUMNS = ", ".join(_FIELDS)


@dataclass(frozen=True)
class Counts:
    stored: int
    oldest: datetime | None


def _spans(rows) -> list[Span]:
    return [Span(**{**dict(zip(_FIELDS, row, strict=True)), "run_id": str(row[4]) if row[4] else None}) for row in rows]


async def add(pool, batch: Sequence[Span]) -> None:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.executemany(
                f"INSERT INTO trace_records ({_COLUMNS}) VALUES ({', '.join(['%s'] * len(_FIELDS))})"
                " ON CONFLICT (trace_id, span_id) DO NOTHING",
                [(s.trace_id, s.span_id, s.tenant, s.parent_span_id, s.run_id, s.name, s.kind, s.started_at,
                  s.duration_ms, s.status, Jsonb(s.attributes)) for s in batch])
        await conn.commit()


async def trace(pool, trace_id: str) -> list[Span]:
    async with pool.connection() as conn:
        return _spans(await (await conn.execute(
            f"SELECT {_COLUMNS} FROM trace_records WHERE trace_id = %s ORDER BY started_at, span_id",
            (trace_id,))).fetchall())


async def recent(pool, *, limit: int, kind: str | None = None) -> list[Span]:
    """The newest whole turns, runs and jobs, without their steps."""
    kinds = [kind] if kind else ["turn", "run", "job"]
    async with pool.connection() as conn:
        return _spans(await (await conn.execute(
            f"SELECT {_COLUMNS} FROM trace_records WHERE parent_span_id IS NULL AND kind = ANY(%s)"
            " ORDER BY started_at DESC, span_id LIMIT %s", (kinds, limit))).fetchall())


async def counts(pool) -> Counts:
    async with pool.connection() as conn:
        return Counts(*await (await conn.execute("SELECT count(*), min(started_at) FROM trace_records")).fetchone())


async def sweep(conn, *, days: int, max_bytes: int) -> int:
    """Remove what is past the age limit, then the oldest past the size limit, on the caller's connection.
    The size is that of the rows; the indexes are not in it."""
    aged = await conn.execute("DELETE FROM trace_records WHERE started_at < now() - make_interval(days => %s)", (days,))
    large = await conn.execute(
        "DELETE FROM trace_records t USING (SELECT trace_id, span_id, sum(pg_column_size(r.*)) OVER"
        " (ORDER BY started_at DESC, span_id) AS upto FROM trace_records r) kept"
        " WHERE t.trace_id = kept.trace_id AND t.span_id = kept.span_id AND kept.upto > %s", (max_bytes,))
    return aged.rowcount + large.rowcount
