"""The rows of routines (migration 048), in the tenant's scope. No word of theirs goes to a log or an event."""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from app.local import tenancy
from app.local.context import zone

ACTIVE, PAUSED = "active", "paused"
NEW, NOTHING_NEW, FAILED, NETWORK_OFF = "new", "nothing_new", "failed", "network_off"
MOST = 3                        # active at a time (VOX-AGT-012 item 5)
HISTORY = 30


@dataclass(frozen=True)
class Routine:
    id: str
    title: str
    task: str
    searches: tuple[str, ...]
    about: str
    days: tuple[int, ...]
    at_minute: int
    zone: str
    thread_id: str
    state: str
    next_number: int
    next_at: datetime | None
    created_at: datetime

    def after(self, moment: datetime) -> datetime:
        """The next time after `moment`, on the clock of its zone. A time that the clock change skips comes an hour later."""
        tz = zone(self.zone)
        day = moment.astimezone(tz).date()
        for ahead in range(9):
            on = day + timedelta(days=ahead)
            at = datetime(on.year, on.month, on.day, self.at_minute // 60, self.at_minute % 60, tzinfo=tz)
            if on.isoweekday() in self.days and at > moment:
                return at
        raise ValueError("a routine without a day")


_COLUMNS = "id::text, title, task, searches, about, days, at_minute, zone, thread_id::text, state, next_number, next_at, created_at"


def _routine(r: dict) -> Routine:
    return Routine(**{**r, "searches": tuple(r["searches"]), "days": tuple(r["days"])})


class Store:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Store:
        return cls(app.state.store.pool)

    async def _all(self, sql: str, params: Sequence | dict = ()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else []
            await conn.commit()
        return rows

    async def add(self, r: Routine, now: datetime) -> bool:
        """False: there is one with this name."""
        try:
            await self._all(
                "INSERT INTO routines (id, tenant, title, task, searches, about, days, at_minute, zone, thread_id, state, next_number, next_at, created_at, changed_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (r.id, tenancy.current_tenant(), r.title, r.task, list(r.searches), r.about, list(r.days), r.at_minute, r.zone, r.thread_id, r.state,
                 r.next_number, r.next_at, now, now))
        except UniqueViolation:
            return False
        return True

    async def get(self, routine: str) -> Routine | None:
        rows = await self._all(f"SELECT {_COLUMNS} FROM routines WHERE id = %s", (routine,))
        return _routine(rows[0]) if rows else None

    async def all(self) -> list[Routine]:
        return [_routine(r) for r in await self._all(f"SELECT {_COLUMNS} FROM routines ORDER BY state, created_at DESC")]

    async def named(self, title: str) -> Routine | None:
        rows = await self._all(f"SELECT {_COLUMNS} FROM routines WHERE lower(title) = lower(%s)", (title,))
        return _routine(rows[0]) if rows else None

    async def in_thread(self, thread: str) -> bool:
        return bool(await self._all("SELECT 1 FROM routines WHERE thread_id = %s LIMIT 1", (thread,)))

    async def active(self) -> int:
        return (await self._all("SELECT count(*) AS n FROM routines WHERE state = 'active'"))[0]["n"]

    async def set(self, routine: str, now: datetime, **values) -> Routine | None:
        """`values` are columns, named by this program and never by a caller."""
        values = {k: list(v) if isinstance(v, tuple) else v for k, v in values.items()}
        names = ", ".join(f"{k} = %({k})s" for k in values)
        rows = await self._all(f"UPDATE routines SET {names}, changed_at = %(now)s WHERE id = %(id)s RETURNING {_COLUMNS}", {**values, "now": now, "id": routine})
        return _routine(rows[0]) if rows else None

    async def remove(self, routine: str) -> bool:
        return bool(await self._all("DELETE FROM routines WHERE id = %s RETURNING 1 AS gone", (routine,)))

    # ── each time ────────────────────────────────────────────────────────────

    async def begin(self, routine: str, number: int, due: datetime, now: datetime) -> bool:
        """False: this time was done before. One that was cut off is done again: it only reads."""
        return bool(await self._all(
            "INSERT INTO routine_runs (id, tenant, routine_id, number, due_at, started_at) VALUES (%s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (routine_id, number) DO UPDATE SET started_at = EXCLUDED.started_at WHERE routine_runs.ended_at IS NULL RETURNING 1 AS mine",
            (str(uuid.uuid4()), tenancy.current_tenant(), routine, number, due, now)))

    async def end(self, routine: str, number: int, now: datetime, outcome: str, *, found: int = 0, shown: int = 0, run: str | None = None) -> None:
        await self._all("UPDATE routine_runs SET ended_at = %s, outcome = %s, found = %s, shown = %s, ask_run_id = %s WHERE routine_id = %s AND number = %s",
                        (now, outcome, found, shown, run, routine, number))

    async def history(self, routine: str) -> list[dict]:
        return await self._all("SELECT number, due_at, started_at, ended_at, outcome, found, shown, ask_run_id::text FROM routine_runs WHERE routine_id = %s"
                               " ORDER BY number DESC LIMIT %s", (routine, HISTORY))

    async def seen(self, routine: str) -> frozenset[str]:
        return frozenset(r["key"] for r in await self._all("SELECT key FROM routine_seen WHERE routine_id = %s", (routine,)))

    async def saw(self, routine: str, keys: Sequence[str], now: datetime) -> None:
        for key in dict.fromkeys(keys):
            await self._all("INSERT INTO routine_seen (routine_id, key, tenant, at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING", (routine, key, tenancy.current_tenant(), now))
