"""Work that comes round, kept in rows so that a restart neither resets it nor loses it (migration 065).

The scheduler asks two things, as it does of everything else that comes due:

    next_at()     when the next one is, for its sleep
    fire(now)     take what is due and start it, each as a task of its own

Who has a job in hand has its lease. The lease is longer than the job may take, and an engine that starts gives back what the one
before it had in hand. A job that fails is tried again, later each time, and keeps no other waiting. After MOST_TRIES it waits for its next
regular time. A time that passed while the engine was off is done once, or left out: the job says which.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.local import tenancy
from app.local.heartbeat.beat import Beat

log = logging.getLogger("app.local.heartbeat")

RUN_ONCE, SKIP = "run_once", "skip"
SETTLE = timedelta(seconds=45)          # after a start: models and connectors are up by then
LEASE_ROOM = 60.0
AGAIN_S, MOST_AGAIN_S = 60.0, 1800.0
MOST_TRIES = 5
LATE = timedelta(minutes=5)             # a time this long ago was missed, and is not just due


@dataclass(frozen=True)
class Job:
    name: str
    work: Callable[[], Awaitable[object]]
    every_s: float = 0.0                # or
    at: time | None = None              # each day at this time, on this device's clock
    catch_up: str = RUN_ONCE
    most_s: float = 900.0
    look: bool = False                  # it only looks whether there is something to do: told in the log when there was


@dataclass(frozen=True)
class Row:
    name: str
    next_run_at: datetime
    running: bool
    attempts: int
    catch_up: str
    last_ok_at: datetime | None
    last_error: str
    last_error_at: datetime | None


def next_time(job: Job, now: datetime, tz: ZoneInfo) -> datetime:
    if job.at is None:
        return now + timedelta(seconds=job.every_s)
    here = now.astimezone(tz)
    today = datetime.combine(here.date(), job.at, tz)
    return (today if today > here else datetime.combine(here.date() + timedelta(days=1), job.at, tz)).astimezone(UTC)


def again_after(tries: int) -> timedelta:
    return timedelta(seconds=min(MOST_AGAIN_S, AGAIN_S * 2 ** max(0, tries - 1)))


class Periodic:
    def __init__(self, app, jobs: Sequence[Job], beat: Beat, tz: ZoneInfo, *, changed: Callable[[], None] = lambda: None) -> None:
        self._app, self._jobs, self._beat, self._tz, self._changed = app, {j.name: j for j in jobs}, beat, tz, changed
        self._from: datetime | None = None
        self._tasks: set[asyncio.Task] = set()

    async def _sql(self, sql: str, params: Sequence = ()) -> list[tuple]:
        with tenancy.system_scope():
            async with self._app.state.store.pool.connection() as conn:
                cur = await conn.execute(sql, params)
                rows = await cur.fetchall() if cur.description else []
                await conn.commit()
                return rows

    async def _begin(self, now: datetime) -> None:
        """Once for each start: a row for every job, what the last engine had in hand given back, and missed times left out that say so."""
        for job in self._jobs.values():
            first = now if job.at is None else next_time(job, now, self._tz)
            await self._sql("INSERT INTO periodic_jobs AS p (name, next_run_at, catch_up) VALUES (%s, %s, %s)"
                            " ON CONFLICT (name) DO UPDATE SET catch_up = EXCLUDED.catch_up, lease_until = NULL", (job.name, first, job.catch_up))
            if job.catch_up == SKIP:
                await self._sql("UPDATE periodic_jobs SET next_run_at = %s WHERE name = %s AND next_run_at < %s",
                                (next_time(job, now, self._tz), job.name, now - LATE))
        self._from = now + SETTLE

    async def fire(self, now: datetime) -> int:
        if self._from is None:
            await self._begin(now)
        if now < self._from:
            return 0
        started = 0
        for job in self._jobs.values():
            taken = await self._sql(
                "UPDATE periodic_jobs SET lease_until = %s, attempts = attempts + 1, last_begun_at = %s"
                " WHERE name = %s AND next_run_at <= %s AND (lease_until IS NULL OR lease_until <= %s) RETURNING attempts",
                (now + timedelta(seconds=job.most_s + LEASE_ROOM), now, job.name, now, now))
            if taken:
                task = asyncio.create_task(self._run(job, taken[0][0]), name=f"periodic-{job.name}", context=contextvars.Context())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
                started += 1
        return started

    async def next_at(self) -> datetime | None:
        rows = await self._sql("SELECT count(*), min(CASE WHEN lease_until IS NULL THEN next_run_at ELSE GREATEST(lease_until, next_run_at) END)"
                               " FROM periodic_jobs WHERE name = ANY(%s)", (list(self._jobs),))
        count, at = rows[0]
        if count < len(self._jobs):             # the rows went with an erase: they are made again
            self._from = None
            return datetime.now(UTC) + timedelta(seconds=5)
        return max(at, self._from) if at is not None and self._from is not None else at

    async def _run(self, job: Job, tries: int) -> None:
        if not job.look:
            self._beat.fired(job.name)
        error = ""
        try:
            done = await asyncio.wait_for(job.work(), job.most_s)
            if job.look and done:
                self._beat.fired(job.name)
        except Exception as exc:  # noqa: BLE001 - one job's trouble is not the next one's
            error = type(exc).__name__
            self._beat.failed(job.name, exc)
            log.warning("heartbeat: job failed job=%s tries=%d error=%s", job.name, tries, error)
        now = datetime.now(UTC)
        try:
            if not error:
                await self._sql("UPDATE periodic_jobs SET lease_until = NULL, attempts = 0, next_run_at = %s, last_ok_at = %s WHERE name = %s",
                                (next_time(job, now, self._tz), now, job.name))
            else:
                last = tries >= MOST_TRIES
                await self._sql("UPDATE periodic_jobs SET lease_until = NULL, attempts = %s, next_run_at = %s, last_error = %s, last_error_at = %s"
                                " WHERE name = %s", (0 if last and job.at is not None else tries, self._after(job, now, tries, last), error, now, job.name))
        except Exception as exc:  # noqa: BLE001 - its lease runs out, and it is taken again
            log.warning("heartbeat: the end of a job was not written down job=%s error=%s", job.name, type(exc).__name__)
        self._changed()

    def _after(self, job: Job, now: datetime, tries: int, last: bool) -> datetime:
        if last and job.at is not None:
            return next_time(job, now, self._tz)
        return now + max(again_after(tries), timedelta(seconds=min(job.every_s, MOST_AGAIN_S)))

    async def rows(self) -> list[Row]:
        found = await self._sql("SELECT name, next_run_at, lease_until IS NOT NULL AND lease_until > now(), attempts, catch_up, last_ok_at, last_error, last_error_at"
                                " FROM periodic_jobs WHERE name = ANY(%s) ORDER BY next_run_at", (list(self._jobs),))
        return [Row(*r) for r in found]

    async def stop(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
