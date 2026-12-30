"""That the engine is alive (app/local/heartbeat/, docs/heartbeat.md).

    GET /health          open, and quick: it asks no database and no model, so that it answers while they do not. 503 when no pass of the
                         scheduler ended for three minutes. What restarts the engine and what tells the owner from outside ask this
    GET /v1/heartbeat    for the screen: the last pass, what is due next, recent failures, and the starts of the engine and why

Names of jobs, times and kinds of errors. Never a word of anybody's.
"""
from __future__ import annotations

import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app.local.heartbeat.beat import STALE_S, beat_of
from app.local.version import engine_version

log = logging.getLogger(__name__)
router = APIRouter(tags=["heartbeat"])

MOST_DUE, MOST_FAILURES, MOST_STARTS = 12, 10, 10
# What the scheduler asks, by the module it comes from, and what the screen calls it.
ASKED = {
    "chief_of_staff.schedule": "brief", "occasions.look": "calendar", "occasions.tell": "calendar_reminder", "responsibilities.service": "watch",
    "responsibilities.tell": "watch_result", "routines.service": "routine", "work.lane": "long_work", "checkins.schedule": "checkin", "nudges.schedule": "nudge",
}


class Health(BaseModel):
    status: Literal["ok", "unhealthy"]
    version: str
    ageS: int = Field(description="Seconds since the scheduler last ended a pass, or since the start when it has not ended one.")
    error: str | None = None
    detail: str | None = None


class Due(BaseModel):
    name: str
    at: datetime
    running: bool = False
    attempts: int = 0
    lastOkAt: datetime | None = None
    lastError: str = ""


class Entry(BaseModel):
    at: datetime
    name: str
    detail: str = ""


class HeartbeatView(BaseModel):
    ok: bool
    staleAfterS: int
    startedAt: datetime | None
    lastTickAt: datetime | None
    lastFiredAt: datetime | None
    lastFired: str
    lastErrorAt: datetime | None
    lastError: str
    due: list[Due] = Field(description="What comes next, the soonest first: the engine's own work, and what the person set.")
    failures: list[Entry]
    starts: list[Entry] = Field(description="name: start, restart, watchdog (it did not answer and was started again) or crash (it ended by itself).")
    calendarPaused: bool = Field(description="On a Mac: nobody is logged in on the engine's computer, and the part that reads the calendar starts at login.")
    restartsToday: int = Field(description="Starts in the last 24 hours after a crash or by the watchdog.")


@router.get("/health", response_model=Health, response_model_exclude_none=True, responses={503: {"model": Health}})
async def get_health(request: Request, response: Response) -> Health:
    beat = beat_of(request.app)
    if beat is not None and beat.ok:
        return Health(status="ok", version=engine_version(), ageS=int(beat.age_s))
    response.status_code = 503
    return Health(status="unhealthy", version=engine_version(), ageS=int(beat.age_s) if beat is not None else 0,
                  error="heartbeat_stale", detail="the scheduler did not end a pass for too long")


def _nobody_logged_in() -> bool:
    """macOS gives the console to the person who is logged in, and to root while nobody is."""
    try:
        return sys.platform == "darwin" and os.stat("/dev/console").st_uid != os.getuid()
    except OSError:
        return False


async def _persons(app) -> list[Due]:
    """What the person in scope has coming, one line for each kind."""
    scheduler = getattr(app.state, "due_scheduler", None)
    if scheduler is None:
        return []
    found: dict[str, datetime] = {}
    asked = [(".".join(type(o).__module__.split(".")[-2:]), o.next_at) for o in (scheduler.also, *getattr(app.state, "also_due", ())) if o is not None]
    for module, next_at in [("reminder", scheduler.next_reminder), *asked]:
        name = ASKED.get(module, "reminder" if module == "reminder" else "other")
        try:
            at = await next_at()
        except Exception as exc:  # noqa: BLE001 - one that cannot say costs its own line
            log.warning("heartbeat: next time not known name=%s error=%s", name, type(exc).__name__)
            continue
        if at is not None and (name not in found or at < found[name]):
            found[name] = at
    return [Due(name=name, at=at) for name, at in found.items()]


@router.get("/v1/heartbeat", response_model=HeartbeatView)
async def get_heartbeat(request: Request) -> HeartbeatView:
    app = request.app
    beat, periodic = beat_of(app), getattr(app.state, "periodic", None)
    due = await _persons(app)
    if periodic is not None:
        due += [Due(name=r.name, at=r.next_run_at, running=r.running, attempts=r.attempts, lastOkAt=r.last_ok_at, lastError=r.last_error if r.attempts else "")
                for r in await periodic.rows()]
    failures = await beat.logged("failure", MOST_FAILURES) if beat is not None else []
    starts = await beat.logged("start", MOST_STARTS) if beat is not None else []
    since = datetime.now(UTC) - timedelta(days=1)
    said = beat.state() if beat is not None else dict(ok=False, startedAt=None, lastTickAt=None, lastFiredAt=None, lastFired="", lastErrorAt=None, lastError="")
    return HeartbeatView(**said, staleAfterS=int(STALE_S), due=sorted(due, key=lambda d: d.at)[:MOST_DUE],
                         failures=[Entry(at=at, name=name, detail=detail) for at, name, detail in failures],
                         starts=[Entry(at=at, name=name) for at, name, _ in starts],
                         calendarPaused=_nobody_logged_in(),
                         restartsToday=sum(1 for at, name, _ in starts if name in ("crash", "watchdog") and at >= since))
