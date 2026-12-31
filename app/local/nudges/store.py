"""The nudges and what the person wants of each kind (migration 075), and the only ways they change."""
from __future__ import annotations

import json
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.local import tenancy

MEETING, LEAVE, CONFLICT, COMMITMENT = "meeting_soon", "time_to_leave", "conflict", "commitment_due"
KINDS = (MEETING, LEAVE, CONFLICT, COMMITMENT)
TIMELY = (MEETING, LEAVE)               # worth a word at that moment only
WAITING, ASKING, DELIVERED, BRIEFING, BRIEFED, SKIPPED, DONE, DISMISSED, NEVER, EXPIRED, WITHDRAWN = (
    "waiting", "asking", "delivered", "briefing", "briefed", "skipped", "done", "dismissed", "never", "expired", "withdrawn")
DO, LATER, DISMISS = "do", "later", "dismiss"
ACTIONS = (DO, LATER, DISMISS, NEVER)
IN_A_ROW, LEAST_WEIGHT = 3, 0.125
TEXT_DAYS, ROW_DAYS = 30, 90


@dataclass(frozen=True)
class Candidate:
    """Something noticed. `payload` is what the contract holds beside the columns."""

    kind: str
    key: str
    priority: int
    deliver_after: datetime
    expires_at: datetime
    payload: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Nudge:
    id: str
    kind: str
    dedupe_key: str
    priority: int
    payload: dict
    status: str
    deliver_after: datetime
    expires_at: datetime
    delivered_at: datetime | None
    response: str
    sample: bool


@dataclass(frozen=True)
class Pref:
    kind: str
    enabled: bool = True
    weight: float = 1.0


_ROW = "id::text, kind, dedupe_key, priority, payload, status, deliver_after, expires_at, delivered_at, response, sample"


def _nudge(row) -> Nudge:
    return Nudge(*(v.astimezone(UTC) if isinstance(v, datetime) else v for v in row))


def is_id(text: str) -> bool:
    try:
        return str(uuid.UUID(text)) == text.lower()
    except (ValueError, AttributeError, TypeError):
        return False


class Nudges:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Nudges:
        return cls(app.state.store.pool)

    async def _rows(self, sql: str, params=()) -> list[tuple]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, params)
            rows = await cur.fetchall() if cur.description else []
            await conn.commit()
        return rows

    async def _nudges(self, sql: str, params=()) -> list[Nudge]:
        return [_nudge(row) for row in await self._rows(sql, params)]

    # ── the rows ─────────────────────────────────────────────────────────────

    async def in_state(self, *states: str) -> list[Nudge]:
        """The most important first."""
        return await self._nudges(f"SELECT {_ROW} FROM nudges WHERE status = ANY(%s) ORDER BY priority DESC, deliver_after LIMIT 200", (list(states),))

    async def get(self, nudge_id: str) -> Nudge | None:
        found = await self._nudges(f"SELECT {_ROW} FROM nudges WHERE id = %s", (nudge_id,)) if is_id(nudge_id) else []
        return found[0] if found else None

    async def by_keys(self, keys: Sequence[str]) -> dict[str, Nudge]:
        return {n.dedupe_key: n for n in await self._nudges(f"SELECT {_ROW} FROM nudges WHERE dedupe_key = ANY(%s)", (list(keys),))}

    async def told(self, limit: int) -> list[Nudge]:
        """Those that were told, the newest first: "why did you say that?"."""
        return await self._nudges(f"SELECT {_ROW} FROM nudges WHERE delivered_at IS NOT NULL ORDER BY delivered_at DESC LIMIT %s", (limit,))

    async def add(self, c: Candidate, status: str, *, sample: bool = False) -> Nudge | None:
        """None: this was noticed before, whatever became of it."""
        made = await self._nudges(
            "INSERT INTO nudges (id, kind, dedupe_key, priority, payload, status, deliver_after, expires_at, sample) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)"
            f" ON CONFLICT (dedupe_key) DO NOTHING RETURNING {_ROW}",
            (str(uuid.uuid4()), c.kind, c.key, c.priority, json.dumps(c.payload), status, c.deliver_after, c.expires_at, sample))
        return made[0] if made else None

    async def move(self, n: Nudge, to: str, *, only_from: Collection[str] = (), payload: dict | None = None, **columns) -> Nudge | None:
        """Another state, for one caller only: None when it is not in `only_from` any more. `payload`: what changes in it."""
        assert set(columns) <= {"deliver_after", "delivered_at", "response", "expires_at", "priority"}
        sets = "".join(f", {name} = %s" for name in columns)
        found = await self._nudges(f"UPDATE nudges SET status = %s, payload = payload || %s::jsonb{sets} WHERE id = %s AND status = ANY(%s) RETURNING {_ROW}",
                                   (to, json.dumps(payload or {}), *columns.values(), n.id, list(only_from or (n.status,))))
        return found[0] if found else None

    async def over(self, now: datetime) -> list[Nudge]:
        """Past its end: dropped when it was not told, and off the screen when it was."""
        return await self._nudges(f"UPDATE nudges SET status = 'expired' WHERE status IN ('waiting', 'asking', 'delivered', 'briefing') AND expires_at <= %s RETURNING {_ROW}", (now,))

    async def gone(self, kinds: Collection[str], keys: Collection[str]) -> list[Nudge]:
        """Of these kinds only these are still so. A sample is about nothing, so it stays."""
        return await self._nudges(f"UPDATE nudges SET status = 'withdrawn' WHERE status IN ('waiting', 'delivered', 'briefing') AND NOT sample AND kind = ANY(%s)"
                                  f" AND NOT dedupe_key = ANY(%s) RETURNING {_ROW}", (list(kinds), list(keys)))

    # ── what the person wants ────────────────────────────────────────────────

    async def prefs(self) -> dict[str, Pref]:
        rows = {r[0]: Pref(*r) for r in await self._rows("SELECT kind, enabled, weight FROM nudge_prefs")}
        return {kind: rows.get(kind, Pref(kind)) for kind in KINDS}

    async def switch(self, kind: str, enabled: bool) -> None:
        """Switched on again it comes as often as at first."""
        await self._rows("INSERT INTO nudge_prefs (kind, enabled) VALUES (%s, %s) ON CONFLICT (kind) DO UPDATE SET enabled = EXCLUDED.enabled, weight = 1, credit = 0, dismissed = 0", (kind, enabled))

    async def turn(self, kind: str) -> bool:
        """Whether this one of its kind may come: each adds the weight, and a whole one is spent. With 0.5 that is every second one."""
        found = await self._rows("SELECT weight, credit FROM nudge_prefs WHERE kind = %s", (kind,))
        if not found:
            return True
        whole = sum(found[0])
        may = whole > 0.999
        await self._rows("UPDATE nudge_prefs SET credit = %s WHERE kind = %s", (whole - may, kind))
        return may

    async def learned(self, kind: str, action: str) -> None:
        """Three dismissals in a row: half as often. Something that was wanted: twice as often again, up to always."""
        if action == DISMISS:
            await self._rows("INSERT INTO nudge_prefs AS p (kind, dismissed) VALUES (%(k)s, 1) ON CONFLICT (kind) DO UPDATE SET"
                             " weight = CASE WHEN p.dismissed + 1 >= %(n)s THEN GREATEST(%(least)s, p.weight / 2) ELSE p.weight END,"
                             " dismissed = CASE WHEN p.dismissed + 1 >= %(n)s THEN 0 ELSE p.dismissed + 1 END", {"k": kind, "n": IN_A_ROW, "least": LEAST_WEIGHT})
        else:
            await self._rows("UPDATE nudge_prefs SET dismissed = 0, weight = CASE WHEN %s THEN LEAST(1, weight * 2) ELSE weight END WHERE kind = %s", (action == DO, kind))

    async def spoken(self) -> bool:
        rows = await self._rows("SELECT nudge_spoken FROM proactive_settings")
        return bool(rows and rows[0][0])

    async def set_spoken(self, on: bool) -> None:
        await self._rows("INSERT INTO proactive_settings (tenant, nudge_spoken) VALUES (%s, %s) ON CONFLICT (id) DO UPDATE SET nudge_spoken = EXCLUDED.nudge_spoken", (tenancy.current_tenant(), on))


async def sweep(conn) -> int:
    """Words after 30 days, rows after 90, as for what stands in the outbox."""
    await conn.execute("UPDATE nudges SET payload = '{}' WHERE payload <> '{}' AND made_at < now() - make_interval(days => %s)", (TEXT_DAYS,))
    return (await conn.execute("DELETE FROM nudges WHERE made_at < now() - make_interval(days => %s)", (ROW_DAYS,))).rowcount
