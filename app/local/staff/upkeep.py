"""The engine's own work, as one source of the board: what keeps memory, what the person follows, tidying up, and the backup. It is shown so
that a person sees when something is wrong with it. Nobody sets it here, so it has no actions."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime

from app.local import backups
from app.local.errors import ConflictError
from app.local.heartbeat.periodic import Row
from app.local.staff import states as st
from app.local.staff.states import Assignment, History


@dataclass(frozen=True)
class Upkeep:
    """Jobs of the heartbeat (heartbeat/service.py) that are one thing to a person."""

    id: str
    title: str
    goal: str
    jobs: tuple[str, ...]


WORK = (
    Upkeep("memory", "Memory keeper", "Notes what is worth keeping from your conversations, and keeps it in order.", ("memory_jobs", "project_learning", "memory_upkeep")),
    Upkeep("feeds", "What Vox follows", "Brings the films, series and news you follow before you ask.", ("feeds",)),
    Upkeep("tidying", "Tidying up", "Deletes what has passed its time, each night.", ("retention",)),
)


def _one(u: Upkeep, rows: list[Row]) -> Assignment:
    again = next((r for r in rows if r.attempts > 1), None)
    works = any(r.running for r in rows)
    good = [r.last_ok_at for r in rows if r.last_ok_at]
    return Assignment("system", u.id, st.SYSTEM, u.title, st.RETRYING if again else st.WORKING if works else st.SLEEPING, goal=u.goal, state_reason="failed_lately" if again else "",
                      wake_at=min(r.next_run_at for r in rows), created_by="engine", last_outcome="failed" if again else "ok" if good else "", last_at=max(good, default=None), trouble=again is not None)


class System:
    kind = "system"

    def __init__(self, app) -> None:
        self._app = app

    async def assignments(self, since: datetime) -> list[Assignment]:
        periodic = getattr(self._app.state, "periodic", None)
        rows = {r.name: r for r in await periodic.rows()} if periodic is not None else {}
        found = [_one(u, mine) for u in WORK if (mine := [rows[j] for j in u.jobs if j in rows])]
        kept = await asyncio.to_thread(backups.status, self._app.state.settings.backups_dir)
        if kept.state != backups.OFF:
            late = kept.state == backups.LATE
            found.append(Assignment("system", "backup", st.SYSTEM, "Backup", st.SLEEPING, goal="A copy of your data, restored and compared.", state_reason="late" if late else "", created_by="engine",
                                    last_outcome="ok" if kept.last_good_at else "", last_at=kept.last_good_at, trouble=late))
        return found

    async def history(self, source_id: str) -> History | None:
        return History() if source_id == "backup" or source_id in {u.id for u in WORK} else None

    async def act(self, source_id: str, action: str, until: datetime | None = None) -> None:
        raise ConflictError("the engine's own work is not set here")


def sources(app) -> list:
    return [System(app)]
