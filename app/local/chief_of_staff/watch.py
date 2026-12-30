"""Does the work that must run by itself still run (VOX-AGT-016 item 12).

A job that crashes can say so. One that never starts cannot, so what is checked is when a job last
ended well, not that a schedule for it exists.

    done(app, name, ok)     a job reports each time it ends. One line at the end of the job
    untold(app)             what is broken now and was not said yet: the next brief says it
    told(app, problems)     it was said. It is not said again until the job has worked in between

To watch another job, add a line to WATCHED and call done() where the job ends.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.local import tenancy

log = logging.getLogger("app.local.chief_of_staff.watch")

BRIEF, MEMORY, CALENDAR = "brief", "memory_upkeep", "look_ahead"
NIGHT = "memory_night"          # kept so that a missed night is made up for; not watched on its own
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Watched:
    says: str               # completes "... has not run for two days"
    every: timedelta        # with some room: later than this is too late
    # How long the engine must have been up before lateness counts. A job that runs while the engine
    # is up needs the chance to; the brief is late whatever the reason.
    settle: timedelta = timedelta(0)


WATCHED = {
    BRIEF: Watched("The morning brief", timedelta(hours=26)),
    CALENDAR: Watched("The look ahead in your calendar", timedelta(hours=26), settle=timedelta(hours=1)),
    MEMORY: Watched("The upkeep of memory", timedelta(hours=26), settle=timedelta(hours=2)),
}


@dataclass(frozen=True)
class Problem:
    name: str
    text: str


async def _rows(app, sql: str, params=()) -> list[tuple]:
    async with app.state.store.pool.connection() as conn:
        cur = await conn.execute(sql, params)
        rows = await cur.fetchall() if cur.description else []
        await conn.commit()
    return rows


def _now(app) -> datetime:
    clock = getattr(app.state, "clock", None)
    return clock() if clock else datetime.now(UTC)


async def done(app, name: str, ok: bool) -> None:
    """A job ended, well or badly. Never raises: a job is not stopped by the note about it."""
    try:
        now = _now(app)
        await _rows(
            app, "INSERT INTO scheduled_work AS w (name, tenant, ran_at, failed_at) VALUES (%s, %s, %s, %s)"
                 " ON CONFLICT (name) DO UPDATE SET ran_at = COALESCE(EXCLUDED.ran_at, w.ran_at),"
                 " failed_at = EXCLUDED.failed_at, told_at = CASE WHEN EXCLUDED.failed_at IS NULL THEN NULL ELSE w.told_at END",
            (name, tenancy.current_tenant(), now if ok else None, None if ok else now))
    except Exception as exc:  # noqa: BLE001
        log.warning("watch: job=%s not noted error=%s", name, type(exc).__name__)


async def last_done(app, name: str) -> datetime | None:
    """When a job last ended well."""
    rows = await _rows(app, "SELECT ran_at FROM scheduled_work WHERE name = %s", (name,))
    return rows[0][0] if rows else None


async def begin(app, name: str) -> None:
    """The job is due from now on: its first run is late when it does not come."""
    await _rows(app, "INSERT INTO scheduled_work (name, tenant, ran_at) VALUES (%s, %s, %s)"
                     " ON CONFLICT (name) DO UPDATE SET ran_at = EXCLUDED.ran_at, failed_at = NULL, told_at = NULL",
                (name, tenancy.current_tenant(), _now(app)))


async def forget(app, name: str) -> None:
    """The person turned it off."""
    await _rows(app, "DELETE FROM scheduled_work WHERE name = %s", (name,))


async def untold(app) -> list[Problem]:
    now = _now(app)
    started = datetime.fromtimestamp(getattr(app.state, "started_at", 0) or 0, UTC)
    found = []
    for name, ran_at, failed_at in await _rows(
            app, "SELECT name, ran_at, failed_at FROM scheduled_work WHERE told_at IS NULL"):
        job = WATCHED.get(name)
        if job is None:
            continue
        if failed_at is not None:
            found.append(Problem(name, f"{job.says} failed the last time."))
        elif ran_at is not None and now - ran_at > job.every and now - started >= job.settle:
            days = max(1, (now - ran_at) // _DAY)
            found.append(Problem(name, f"{job.says} has not run for {'a day' if days == 1 else f'{days} days'}."))
    return found


async def told(app, problems: Sequence[Problem]) -> None:
    if problems:
        await _rows(app, "UPDATE scheduled_work SET told_at = %s WHERE name = ANY(%s)",
                    (_now(app), [p.name for p in problems]))
