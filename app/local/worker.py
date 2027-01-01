"""Entry point of the worker: a process beside the engine in which specialists do their work (docs/career-scout.md).

    python -m app.local.worker

The same code and the same settings as the engine, and no second engine: it opens no port, answers no request, changes no table and starts
neither microphone, voice nor scheduler. It takes work from the database, one piece at a time, and hands the result in there. launchd keeps it
running with a lower priority (scripts/worker-service.sh). When it ends, for any reason, the engine goes on, and so does its work with the next
worker.

It ends by itself, to be started again, when the installed program is another one than it runs (after a release), and while its switch is off,
every five minutes, so that a changed setting is seen.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from types import SimpleNamespace

from app.local.config import Config
from app.local.version import engine_version

log = logging.getLogger("app.local.worker")

LOOK_AGAIN_S = 300.0
NICE = 10


async def make_app(settings) -> SimpleNamespace:
    """What the steps need of an app: the database, the settings, the product's profile, traces and the ledger of what the models did."""
    from voxscribe.profile.loader import load_profile

    from app.local.egress import gate
    from app.local.observability.tracer import Tracer
    from app.local.store import Store
    from app.local.usage import meter, rates
    from app.local.usage.ledger import Ledger

    app = SimpleNamespace(state=SimpleNamespace(settings=settings, profile=load_profile(os.environ.get("VOXSCRIBE_PROFILE") or None)))
    app.state.store = await Store.create(settings.database_url, enforced=settings.tenancy_enforced)
    app.state.tracer = Tracer(app)
    app.state.usage = Ledger(app, rates.read(settings.usage_rates_file))
    meter.use(app.state.usage)
    gate.use(app if settings.egress_log else None)          # its own searches and pages are in the same book
    for keeper in (app.state.tracer, app.state.usage):
        keeper.start()
    return app


async def close(app) -> None:
    from app.local.egress import gate

    if (kept := gate.book()) is not None:
        await kept.settle()
    for keeper in (app.state.tracer, app.state.usage):
        await keeper.stop()
    await app.state.store.close()


async def work(settings) -> None:
    from app.local.ask import scout
    from app.local.ask.scout import graph, handover
    from app.local.harness.worker import Worker

    app = await make_app(settings)
    try:
        if not scout.on(app):
            log.info("worker: nothing to do in this product")
            return await asyncio.sleep(LOOK_AGAIN_S)
        pool, version, looked = app.state.store.pool, engine_version(), time.monotonic()

        async def tenants() -> list[str | None]:
            if not pool.enforced:
                return [None]
            known = await pool.provisioner.known_tenants()
            pool.provisioner.trust(known)           # their tables are the engine's to change, and never this process's
            return known

        def replaced() -> bool:
            nonlocal looked
            if time.monotonic() - looked < 30:
                return False
            looked = time.monotonic()
            return engine_version() != version

        log.info("worker: ready version=%s agents=%s", version, handover.SPEC.id)
        await Worker(app, {handover.SPEC.id: (handover.SPEC, graph.do)}, version=version).forever(tenants, leave=replaced)
        log.info("worker: another version is installed, so this one ends")
    finally:
        await close(app)


async def main() -> None:
    from app.local.engine import _install_app_local_handler

    settings = Config.from_env()
    _install_app_local_handler(settings.log_level)
    if not settings.scout_agent_enabled:
        log.info("worker: switched off")
        return await asyncio.sleep(LOOK_AGAIN_S)
    task = asyncio.ensure_future(work(settings))
    for name in (signal.SIGTERM, signal.SIGINT):        # what is under way goes back to the queue with its steps
        asyncio.get_running_loop().add_signal_handler(name, task.cancel)
    try:
        await task
    except asyncio.CancelledError:
        log.info("worker: stopped")


def run() -> None:
    try:
        os.nice(NICE - os.nice(0))
    except OSError:
        pass                    # it runs all the same
    asyncio.run(main())


if __name__ == "__main__":
    sys.exit(run())
