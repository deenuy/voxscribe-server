"""Whether a person is talking with Vox or waits for an answer, for a worker in another process (migration 082, live_presence).

    Beacon      in the engine: looks ten times a second at what the engine knows anyway, and writes one row when that changes. It runs
                beside everything else. No turn waits for it, and when it cannot write, nothing happens to a turn
    Presence    in the worker: reads the row. `busy` counts for as long as the row says and no longer, so an engine that ended while
                somebody talked holds nobody up for ever. A row that cannot be read is taken for a person who is there, for as long

The row belongs to the machine and not to a tenant: they share one model server. No word, no name and no identifier is in it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from app.local import tenancy

log = logging.getLogger("app.local.harness.presence")

LOOK_S, SAY_AGAIN_S, COUNTS_S = 0.1, 2.0, 8.0       # a look; `busy` is written again; how long it counts without that
WRITE_S = 2.0


class Beacon:
    def __init__(self, app, busy: Callable[[], bool]) -> None:
        self._app, self._busy, self._task = app, busy, None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._watch(), name="live-presence")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _watch(self) -> None:
        said, at = False, 0.0
        while True:
            await asyncio.sleep(LOOK_S)
            try:
                busy, now = self._busy(), time.monotonic()
                if busy != said or busy and now - at >= SAY_AGAIN_S:
                    said, at = busy, now
                    async with asyncio.timeout(WRITE_S):
                        await say(self._app.state.store.pool, busy)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a turn never pays for this. The worker holds itself back when it knows nothing
                log.warning("presence: not written error=%s", type(exc).__name__)
                await asyncio.sleep(1)


async def say(pool, busy: bool) -> None:
    with tenancy.system_scope():
        async with pool.connection() as conn:
            await conn.execute("INSERT INTO live_presence (only_row, busy, until_at, last_at) VALUES (true, %s, now() + make_interval(secs => %s), now())"
                               " ON CONFLICT (only_row) DO UPDATE SET busy = excluded.busy, until_at = excluded.until_at, last_at = excluded.last_at", (busy, COUNTS_S if busy else 0))
            await conn.commit()


class Presence:
    def __init__(self, pool) -> None:
        self._pool, self._until, self._last, self._blind = pool, 0.0, float("-inf"), None

    async def busy(self) -> bool:
        now = time.monotonic()
        try:
            async with asyncio.timeout(WRITE_S):
                with tenancy.system_scope():
                    async with self._pool.connection() as conn:
                        row = await (await conn.execute("SELECT busy, extract(epoch FROM until_at - now())::float8, extract(epoch FROM now() - last_at)::float8 FROM live_presence")).fetchone()
        except Exception as exc:  # noqa: BLE001 - it cannot tell, so somebody is there until the time of such a row is over
            if self._blind is None:
                self._blind = now + COUNTS_S
                log.warning("presence: not read error=%s", type(exc).__name__)
            return now < max(self._until, self._blind)
        self._blind = None
        if row is None:
            return False
        self._until = now + row[1] if row[0] else 0.0
        self._last = now - (row[2] or 0)
        return now < self._until

    async def quiet_for(self) -> float:
        """Seconds since somebody was last there; 0 while they are."""
        return 0.0 if await self.busy() else time.monotonic() - self._last
