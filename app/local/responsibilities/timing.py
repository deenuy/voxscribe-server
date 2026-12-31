"""WHEN a responsibility is looked after, and nothing else (VOX-SCH). It knows an identifier, a number of seconds and the number of
the look, and no word of the person. The rest of the engine knows only `Timing`:

    wake(ref, after_s, number)      call look(ref, number) in so many seconds, also after a restart. Again for the same ref: the new
                                    time and number count
    drop(ref)                       never call it again
    known()                         the refs that have a time

What it promises: the call comes at its time or soon after; again with the same number when it failed or the engine died in it;
never two at once. look(ref, number) says in how many seconds it wants the next one and with which number, or None for never. It
reads all it needs from rows, and called twice with one number it does its work once and gives the same answer. So what is behind this
can be exchanged, by a workflow server for example: the times here are a copy, and the rows of the responsibility are the truth
(service.py puts back what is missing).

`LeasedTiming` keeps the times in Postgres. A worker has a row for LEASE; when it dies, the row is due again after that. The
engine's due-item scheduler asks it when it wants to be woken (voice/due_scheduler.py, AlsoDue).
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import NamedTuple, Protocol

from app.local import tenancy

log = logging.getLogger("app.local.responsibilities.timing")

LEASE = timedelta(seconds=100)          # longer than any look, and short enough to go on two minutes after a kill
AT_ONCE = 4                             # looks at the same moment (VOX-SCH-007)
AGAIN = (1, 5, 15, 60)                  # minutes, after a call that failed


class Next(NamedTuple):
    after_s: int
    number: int


Look = Callable[[str, int], Awaitable[Next | None]]


class Timing(Protocol):
    async def wake(self, ref: str, after_s: int, number: int) -> None: ...

    async def drop(self, ref: str) -> None: ...

    async def known(self) -> set[str]: ...


class LeasedTiming:
    def __init__(self, app, look: Look, *, table: str = "watch_alarms", lease: timedelta = LEASE, at_once: int = AT_ONCE) -> None:
        """`table`: where the times are, one for each kind of work. `lease`: longer than any one piece of it."""
        self._app, self._look, self._under_way = app, look, 0
        self._table, self._lease, self._at_once = table, lease, at_once

    async def _do(self, sql: str, params=()) -> list[tuple]:
        async with self._app.state.store.pool.connection() as conn:
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else []
            await conn.commit()
        return rows

    def _replan(self) -> None:
        if (scheduler := getattr(self._app.state, "due_scheduler", None)) is not None:
            scheduler.notify()

    # ── Timing ───────────────────────────────────────────────────────────────

    async def wake(self, ref: str, after_s: int, number: int) -> None:
        await self._do(f"INSERT INTO {self._table} (ref, tenant, number, due_at) VALUES (%s, %s, %s, %s) ON CONFLICT (ref) DO UPDATE"
                       " SET due_at = EXCLUDED.due_at, number = EXCLUDED.number, lease_until = NULL, lease_by = NULL, failures = 0",
                       (ref, tenancy.current_tenant(), number, datetime.now(UTC) + timedelta(seconds=after_s)))
        self._replan()

    async def drop(self, ref: str) -> None:
        await self._do(f"DELETE FROM {self._table} WHERE ref = %s", (ref,))

    async def known(self) -> set[str]:
        return {row[0] for row in await self._do(f"SELECT ref::text FROM {self._table}")}

    async def held(self) -> set[str]:
        """Those that are being looked after at this moment."""
        return {row[0] for row in await self._do(f"SELECT ref::text FROM {self._table} WHERE lease_until > now()")}

    # ── for the scheduler (AlsoDue) ──────────────────────────────────────────

    async def next_at(self) -> datetime | None:
        if self._under_way >= self._at_once:
            return None                 # the end of one plans again
        return (await self._do(f"SELECT min(COALESCE(lease_until, due_at)) FROM {self._table}"))[0][0]

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        now, me = datetime.now(UTC), str(uuid.uuid4())
        taken = await self._do(
            f"UPDATE {self._table} SET lease_until = %s, lease_by = %s WHERE ref IN (SELECT ref FROM {self._table}"
            " WHERE COALESCE(lease_until, due_at) <= %s ORDER BY due_at LIMIT %s FOR UPDATE SKIP LOCKED) RETURNING ref::text, number, failures",
            (now + self._lease, me, now, max(0, self._at_once - self._under_way)))
        self._under_way += len(taken)
        return partial(self._all, taken, me) if taken else None

    async def _all(self, taken: list[tuple[str, int, int]], me: str) -> None:
        await asyncio.gather(*(self._one(*row, me) for row in taken))

    async def _one(self, ref: str, number: int, failures: int, me: str) -> None:
        mine = " WHERE ref = %s AND lease_by = %s"      # a time that was set, or dropped, meanwhile counts more than this one
        try:
            try:
                async with asyncio.timeout(self._lease.total_seconds() - 5):
                    then = await self._look(ref, number)
            except Exception as exc:  # noqa: BLE001 - it is called again, with the same number
                log.warning("timing: a look failed ref=%s number=%d error=%s", ref, number, type(exc).__name__)
                then, failures = Next(60 * AGAIN[min(failures, len(AGAIN) - 1)], number), failures + 1
            else:
                failures = 0
            if then is None:
                await self._do(f"DELETE FROM {self._table}" + mine, (ref, me))
            else:
                await self._do(f"UPDATE {self._table} SET due_at = %s, number = %s, lease_until = NULL, lease_by = NULL, failures = %s" + mine,
                               (datetime.now(UTC) + timedelta(seconds=then.after_s), then.number, failures, ref, me))
        finally:
            self._under_way -= 1
            self._replan()
