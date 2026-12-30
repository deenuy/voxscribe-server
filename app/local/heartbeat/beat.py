"""The heartbeat. The scheduler says that a pass ended, what it fired and what failed. /health answers from memory, so that it answers
while the database does not; the row is for the time after, when somebody asks what happened.

Nothing here raises into the scheduler. What is kept is names of jobs and kinds of errors, never words.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque
from datetime import UTC, datetime, timedelta

from app.local import tenancy

log = logging.getLogger("app.local.heartbeat")

STALE_S = 180.0                 # no pass ended for this long: not healthy
WRITE_S = 5.0
KEPT = timedelta(days=30)
REASON = "VOXSCRIBE_START_REASON"       # set by what starts the engine: watchdog, restart
REASONS = ("watchdog", "restart")


def _kind(exc: BaseException | str) -> str:
    return exc if isinstance(exc, str) else type(exc).__name__


class Beat:
    def __init__(self, app, *, monotonic=time.monotonic) -> None:
        self._app, self._monotonic = app, monotonic
        self._mark = monotonic()                        # the last pass, or the start before there was one
        self.started_at = datetime.now(UTC)
        self.last_tick_at: datetime | None = None
        self.last_fired_at: datetime | None = None
        self.last_fired = ""
        self.last_error_at: datetime | None = None
        self.last_error = ""
        self._failures: deque[tuple[datetime, str, str]] = deque(maxlen=50)     # not written yet

    # ── said by the scheduler ──

    async def tick(self) -> None:
        """A pass ended, with nothing wrong in the pass itself."""
        self._mark, self.last_tick_at = self._monotonic(), datetime.now(UTC)
        await self.write()

    def fired(self, name: str) -> None:
        self.last_fired_at, self.last_fired = datetime.now(UTC), name
        log.info("heartbeat: fired job=%s", name)

    def failed(self, name: str, exc: BaseException | str) -> None:
        self.last_error_at, self.last_error = datetime.now(UTC), f"{name}: {_kind(exc)}"
        self._failures.append((self.last_error_at, name, _kind(exc)))

    # ── asked ──

    @property
    def age_s(self) -> float:
        return self._monotonic() - self._mark

    @property
    def ok(self) -> bool:
        return self.age_s <= STALE_S

    def state(self) -> dict:
        return {"ok": self.ok, "startedAt": self.started_at, "lastTickAt": self.last_tick_at, "lastFiredAt": self.last_fired_at,
                "lastFired": self.last_fired, "lastErrorAt": self.last_error_at, "lastError": self.last_error}

    # ── the rows ──

    async def _do(self, work) -> bool:
        async def run() -> None:
            with tenancy.system_scope():
                async with self._app.state.store.pool.connection() as conn, conn.transaction():
                    await work(conn)
        try:
            await asyncio.wait_for(run(), WRITE_S)
            return True
        except Exception as exc:  # noqa: BLE001 - a beat that could not be written down is still a beat
            log.warning("heartbeat: not written down error=%s", type(exc).__name__)
            return False

    async def write(self) -> None:
        waiting = list(self._failures)

        async def work(conn) -> None:
            await conn.execute(
                "INSERT INTO engine_heartbeat AS h (started_at, last_tick_at, last_fired_at, last_fired, last_error, last_error_at)"
                " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (only_row) DO UPDATE SET started_at = EXCLUDED.started_at,"
                " last_tick_at = COALESCE(EXCLUDED.last_tick_at, h.last_tick_at), last_fired_at = COALESCE(EXCLUDED.last_fired_at, h.last_fired_at),"
                " last_fired = CASE WHEN EXCLUDED.last_fired_at IS NULL THEN h.last_fired ELSE EXCLUDED.last_fired END,"
                " last_error = CASE WHEN EXCLUDED.last_error_at IS NULL THEN h.last_error ELSE EXCLUDED.last_error END,"
                " last_error_at = COALESCE(EXCLUDED.last_error_at, h.last_error_at)",
                (self.started_at, self.last_tick_at, self.last_fired_at, self.last_fired, self.last_error, self.last_error_at))
            for at, name, kind in waiting:
                await conn.execute("INSERT INTO engine_log (at, kind, name, detail) VALUES (%s, 'failure', %s, %s)", (at, name, kind))

        if await self._do(work):
            for _ in waiting:
                self._failures.popleft()

    async def started(self) -> None:
        """A start and why. One that nobody asked for, after an engine that did not end properly, came after a crash."""
        said = os.environ.get(REASON, "")

        async def work(conn) -> None:
            last = await (await conn.execute("SELECT ended_at FROM engine_log WHERE kind = 'start' ORDER BY at DESC LIMIT 1")).fetchone()
            why = said if said in REASONS else "crash" if last is not None and last[0] is None else "start"
            await conn.execute("INSERT INTO engine_log (at, kind, name) VALUES (%s, 'start', %s)", (self.started_at, why))
            await conn.execute("DELETE FROM engine_log WHERE at < %s", (self.started_at - KEPT,))
            log.info("heartbeat: engine started reason=%s", why)
        await self._do(work)

    async def stopped(self) -> None:
        async def work(conn) -> None:
            await conn.execute("UPDATE engine_log SET ended_at = now() WHERE kind = 'start' AND at = %s", (self.started_at,))
        await self._do(work)

    async def logged(self, kind: str, most: int) -> list[tuple[datetime, str, str]]:
        """The newest rows of the log: (when, name, detail)."""
        with tenancy.system_scope():
            async with self._app.state.store.pool.connection() as conn:
                return await (await conn.execute("SELECT at, name, detail FROM engine_log WHERE kind = %s ORDER BY at DESC LIMIT %s", (kind, most))).fetchall()


def beat_of(app) -> Beat | None:
    return getattr(getattr(app, "state", None), "beat", None)
