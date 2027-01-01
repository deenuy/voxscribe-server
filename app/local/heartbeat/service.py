"""Which work comes round by itself, and its start and stop with the engine.

What a person sets keeps the rows it has: reminders and timers, the brief (its day, and a lease in the outbox), check-ins
(`next_due_at`), routines and watches. The same scheduler asks them, so they are not here a second time.
"""
from __future__ import annotations

import logging
from datetime import time

from app.local import record, retention
from app.local.context import device_zone, zone
from app.local.heartbeat.beat import Beat
from app.local.heartbeat.periodic import SKIP, Job, Periodic
from app.local.memory_store import upkeep
from app.local.voice import replying

log = logging.getLogger("app.local.heartbeat")
QUIET_S = 120.0                 # the words of a summary wait until nobody has talked or written for so long


class LearningFailed(Exception):
    """A person's sessions could not be read. learning.py told why in the log."""


async def _learn(app) -> int:
    learner = app.state.project_learner
    read = await learner.round()
    if learner.failed:
        raise LearningFailed
    return read


def jobs_of(app) -> list[Job]:
    """What this engine does by itself. A feature with its switch off has no job."""
    found = [
        Job("memory_upkeep", lambda: upkeep.hourly(app), every_s=3600, most_s=3600),
        Job("retention", lambda: retention.sweep(app), at=time(4, 20), most_s=1800),
        Job("project_learning", lambda: _learn(app), every_s=60, catch_up=SKIP, most_s=3600, look=True),
    ]
    if getattr(app.state, "memory_worker", None) is not None:
        found.append(Job("memory_jobs", lambda: app.state.memory_worker.round(), every_s=20, catch_up=SKIP, most_s=1800, look=True))
    if getattr(app.state, "record", None) is not None:
        found.append(Job("conversations", lambda: record.round(app, lambda: not (replying.conversing(app) or replying.lately(QUIET_S))), every_s=300, catch_up=SKIP, most_s=900, look=True))
    if getattr(app.state, "feeds", None) is not None:
        found.append(Job("feeds", lambda: app.state.feeds.round(), every_s=900, look=True))
    if getattr(app.state, "staff_chief", None) is not None:
        found.append(Job("staff_watch", lambda: app.state.staff_chief.round(), every_s=60, catch_up=SKIP, most_s=120, look=True))
    return found


async def open_everyone(app) -> None:
    """The scheduler serves the people whose data this engine has opened. All of them are, before its first pass: nobody has to open
    the app first for a reminder to come. Only data that exists is opened."""
    pool = app.state.store.pool
    if not pool.enforced:
        return
    for tenant in await pool.provisioner.known_tenants():
        try:
            await pool.provisioner.ensure(tenant)
        except Exception as exc:  # noqa: BLE001 - one person's trouble is not the next one's
            app.state.beat.failed("open_everyone", exc)
            log.error("heartbeat: a person's data could not be opened error=%s", type(exc).__name__)


def start_jobs(app) -> None:
    """After everything a job needs is there."""
    scheduler = getattr(app.state, "due_scheduler", None)
    if scheduler is None:
        log.error("heartbeat: without the scheduler no work comes round")
        return
    app.state.periodic = Periodic(app, jobs_of(app), app.state.beat, zone(device_zone(app.state.settings)), changed=scheduler.notify)
    scheduler.notify()


async def start_beat(app) -> None:
    app.state.beat = Beat(app)
    await app.state.beat.started()
