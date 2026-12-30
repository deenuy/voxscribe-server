"""Vox as the chief of the staff (VOXSCRIBE_STAFF_BOARD): the one post that is always on, and the look that comes with it.

Once a minute, as a job of the heartbeat, and a moment after something changed: the post has its row, each source ends what is over
(Source.tend), runs that say nothing any more are tried again or have failed, and the screens are told when the board is another one than
before. All of it is code. No model is asked, nobody is spoken to, no approval is given and no quiet hour is broken: what needs the
person stands on the board and comes through the notifications that each feature has anyway.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from functools import partial

from app.local import events, tenancy
from app.local.staff import board, handed, person, say, upkeep
from app.local.staff import source as src
from app.local.staff.states import WATCH_FOR
from app.local.staff.store import Rows
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.staff.chief")

CHANGED = "staff.changed"
SETTLE_S = 0.7                          # events come in groups, and a source writes its row before or just after it tells
HEARD = frozenset({"routine.changed", "responsibility.changed", "work.changed", "run.state", "approval.waiting", "approval.decided", "agent.state", "brief.ready", "checkin.due"})


def on(app) -> bool:
    return bool(getattr(getattr(app.state, "settings", None), "staff_board", False)) and product_mode(app) == "personal"


def _tell() -> None:
    events.publish(CHANGED, {"at": datetime.now(UTC).isoformat()})


def changed(app) -> None:
    """Something on the board changed, for whoever is in scope: the screens read it again, at most about once a second."""
    chief = getattr(app.state, "staff_chief", None)
    if chief is not None:
        chief.soon()


class Chief:
    def __init__(self, app) -> None:
        self._app = app
        self._waits: dict[str | None, asyncio.TimerHandle] = {}
        self._last: dict[str | None, tuple] = {}

    def hear(self, kind: str) -> None:
        if kind in HEARD:
            with contextlib.suppress(RuntimeError):         # told outside the loop: the next look finds it
                self.soon()

    def soon(self) -> None:
        tenant = tenancy.current_tenant()
        if tenant not in self._waits:
            self._waits[tenant] = asyncio.get_running_loop().call_later(SETTLE_S, partial(self._now, tenant))      # it keeps the scope that it was asked in

    def _now(self, tenant: str | None) -> None:
        self._waits.pop(tenant, None)
        _tell()

    def stop(self) -> None:
        for handle in self._waits.values():
            handle.cancel()
        self._waits.clear()

    async def round(self) -> int:
        """For each person. How many things were put right."""
        pool, done, failed = self._app.state.store.pool, 0, None
        for tenant in await pool.provisioner.known_tenants() if pool.enforced else [None]:
            with tenancy.tenant_scope(tenant) if tenant is not None else contextlib.nullcontext():
                try:
                    done += await self.look()
                except Exception as exc:  # noqa: BLE001 - one person's trouble is not the next one's; the job is tried again for it
                    log.warning("staff: the look failed error=%s", type(exc).__name__)
                    failed = exc
        if failed is not None:
            raise failed
        return done

    async def look(self) -> int:
        """For the person in scope."""
        now, rows = datetime.now(UTC), Rows.for_app(self._app)
        await rows.adopt(board.CHIEF, now)
        done = await rows.lapse(now)
        for kind, source in src.registered(self._app).items():
            if (tend := getattr(source, "tend", None)) is None:
                continue
            try:
                done += await tend(now)
            except Exception as exc:  # noqa: BLE001 - the others are looked after all the same
                log.warning("staff: a source was not looked after kind=%s error=%s", kind, type(exc).__name__)
        await rows.tidy(now)
        tenant, seen = tenancy.current_tenant(), (await board.read(self._app)).signature
        if self._last.get(tenant) != seen:
            self._last[tenant] = seen
            _tell()
        return done


async def start(app) -> None:
    """With the engine, before its jobs. Nothing with the switch off."""
    if not on(app):
        return
    for source in (*person.sources(app), *handed.sources(app), *upkeep.sources(app)):
        src.register(app, source)
    chief = app.state.staff_chief = Chief(app)
    app.state.watch_lasts = WATCH_FOR
    app.state.also_told = [*getattr(app.state, "also_told", ()), partial(say.told, app)]
    events.hearers.append(chief.hear)
    pool = app.state.store.pool
    if not pool.enforced:                   # with isolation on, each person's post comes with their first look
        try:
            await Rows.for_app(app).adopt(board.CHIEF, datetime.now(UTC))
        except Exception as exc:  # noqa: BLE001 - the first look makes it
            log.warning("staff: the post was not written down error=%s", type(exc).__name__)
    log.info("staff: on, sources=%d", len(src.registered(app)))


def stop(app) -> None:
    chief = getattr(app.state, "staff_chief", None)
    if chief is not None:
        chief.stop()
        with contextlib.suppress(ValueError):
            events.hearers.remove(chief.hear)
