"""The engine's own trace records (VOX-OBS-010): written once, bounded by age and size, handed to the viewer.

The caller is in the tenant's scope; the pool decides whose schema this is. A record waits until the
viewer has it, and is `claimed` while a request that carries it has no known outcome.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from psycopg.types.json import Jsonb

from app.local.observability.spans import Span

_FIELDS = ("trace_id", "span_id", "tenant", "parent_span_id", "run_id", "name", "kind", "started_at", "duration_ms",
           "status", "attributes")
_COLUMNS = ", ".join(_FIELDS)
Key = tuple[str, str]           # (trace id, span id)


@dataclass(frozen=True)
class Counts:
    stored: int
    waiting: int
    oldest: datetime | None
    removed_unsent: int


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


async def counts(pool) -> Counts:
    async with pool.connection() as conn:
        return Counts(*await (await conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE exported_at IS NULL), min(started_at),"
            " (SELECT coalesce(sum(n), 0)::bigint FROM trace_losses) FROM trace_records")).fetchone())


# ── bounds ───────────────────────────────────────────────────────────────────


async def sweep(conn, *, days: int, max_bytes: int) -> int:
    """Remove what is past the age limit, then the oldest past the size limit, on the caller's connection.
    What the viewer never had is counted. The size is that of the rows; the indexes are not in it."""
    gone = 0
    for reason, statement, limit in (
        ("age", "DELETE FROM trace_records WHERE started_at < now() - make_interval(days => %s) RETURNING exported_at",
         days),
        ("size", "DELETE FROM trace_records t USING (SELECT trace_id, span_id, sum(pg_column_size(r.*)) OVER"
                 " (ORDER BY started_at DESC, span_id) AS upto FROM trace_records r) kept"
                 " WHERE t.trace_id = kept.trace_id AND t.span_id = kept.span_id AND kept.upto > %s"
                 " RETURNING t.exported_at", max_bytes),
    ):
        removed, unsent = await (await conn.execute(
            f"WITH gone AS ({statement}) SELECT count(*), count(*) FILTER (WHERE exported_at IS NULL) FROM gone",
            (limit,))).fetchone()
        gone += removed
        if unsent:
            await conn.execute("INSERT INTO trace_losses (reason, n) VALUES (%s, %s)"
                               " ON CONFLICT (reason) DO UPDATE SET n = trace_losses.n + EXCLUDED.n", (reason, unsent))
    return gone


# ── to the viewer ────────────────────────────────────────────────────────────


async def claim(pool, limit: int) -> list[Span]:
    """The oldest records that wait, marked as being sent before they are."""
    returned = ", ".join(f"t.{c}" for c in _FIELDS)
    async with pool.connection() as conn:
        rows = await (await conn.execute(
            "UPDATE trace_records t SET claimed_at = now() FROM (SELECT trace_id, span_id FROM trace_records"
            " WHERE exported_at IS NULL AND claimed_at IS NULL ORDER BY started_at, span_id LIMIT %s"
            " FOR UPDATE SKIP LOCKED) o WHERE t.trace_id = o.trace_id AND t.span_id = o.span_id"
            f" RETURNING {returned}", (limit,))).fetchall()
        await conn.commit()
    return sorted(_spans(rows), key=lambda s: (s.started_at, s.span_id))


async def claimed(pool, *, older_than_s: float, limit: int) -> list[Span]:
    """Records of a request whose outcome nobody knows."""
    async with pool.connection() as conn:
        return _spans(await (await conn.execute(
            f"SELECT {_COLUMNS} FROM trace_records WHERE exported_at IS NULL AND claimed_at <= now()"
            " - make_interval(secs => %s) ORDER BY started_at, span_id LIMIT %s", (older_than_s, limit))).fetchall())


async def _mark(pool, change: str, keys: Iterable[Key]) -> None:
    keys = list(keys)
    if not keys:
        return
    async with pool.connection() as conn:
        await conn.execute(
            f"UPDATE trace_records t SET {change} FROM unnest(%s::text[], %s::text[]) k(trace_id, span_id)"
            " WHERE t.trace_id = k.trace_id AND t.span_id = k.span_id",
            ([k[0] for k in keys], [k[1] for k in keys]))
        await conn.commit()


async def sent(pool, keys: Iterable[Key]) -> None:
    await _mark(pool, "exported_at = now()", keys)


async def release(pool, keys: Iterable[Key]) -> None:
    """The viewer does not have them: they wait again."""
    await _mark(pool, "claimed_at = NULL", keys)


async def any_left_here(pool) -> bool:
    """Whether the viewer may hold something of this tenant."""
    async with pool.connection() as conn:
        return (await (await conn.execute(
            "SELECT EXISTS (SELECT 1 FROM trace_records WHERE claimed_at IS NOT NULL)")).fetchone())[0]
