"""What is done with a responsibility, for the talk (dialog.py) and the routes alike: begin, stop, pause, take up again, change.

The rows are the truth and the timing is a copy (timing.py): each step writes the row first and then sets or drops the time, and
`Keeper` puts back at the start of the engine what a stop between the two left out.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial

from app.local import tenancy
from app.local.outbox import store as o
from app.local.responsibilities import lines
from app.local.responsibilities import store as s
from app.local.responsibilities.look import AFTERWARDS, look, now_of
from app.local.responsibilities.timing import LeasedTiming, Timing
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.responsibilities.service")

BEGIN_S = 30.0


@dataclass(frozen=True)
class Begun:
    watch: s.Watch
    looked: bool                        # a source answered
    already: str | None = None          # what says that it may have happened before


def timing(app) -> Timing:
    """The one of this engine. Something else that keeps times can stand here (timing.py)."""
    found = getattr(app.state, "watch_timing", None)
    if found is None:
        found = app.state.watch_timing = LeasedTiming(app, partial(look, app))
    return found


_beginning: set[asyncio.Task] = set()


async def begin(app, w: s.Watch) -> Begun:
    """The first look, while the person waits, and its time from then on. It goes on when nobody waits any more."""
    task = asyncio.create_task(_begin(app, w), name="watch-begin")
    _beginning.add(task)
    task.add_done_callback(_beginning.discard)
    return await asyncio.shield(task)


async def _begin(app, w: s.Watch) -> Begun:
    await timing(app).wake(w.id, int(BEGIN_S * 2), 1)      # if this engine dies in the next seconds
    try:
        async with asyncio.timeout(BEGIN_S):
            then = await look(app, w.id, 1)
    except Exception as exc:  # noqa: BLE001 - the look is made again at its time
        log.warning("watch: the first look failed id=%s error=%s", w.id, type(exc).__name__)
    else:
        if then is not None:
            await timing(app).wake(w.id, then.after_s, then.number)
        else:
            await timing(app).drop(w.id)
    after = await s.Store.for_app(app).get(w.id) or w
    outbox = o.Outbox.for_app(app)
    first = next((n for n in await outbox.waiting(o.WATCH) if n.ref == w.id and n.key.split(":")[2] == lines.ALREADY), None)
    if first is not None:                                   # it is said here, so it is not told again
        await outbox.receipt(first.id, o.LIST, o.SEEN, now_of(app))
    return Begun(after, after.good_at is not None, first.text if first else None)


async def stop(app, watch_id: str, *, pause: bool = False) -> s.Watch | None:
    after = await s.Store.for_app(app).move(watch_id, s.PAUSED if pause else s.CANCELLED, s.PERSON, now_of(app))
    await timing(app).drop(watch_id)
    return after


async def again(app, watch_id: str) -> s.Watch | None:
    """Paused or ended: it goes on with what it knows, and looks at once."""
    store, now = s.Store.for_app(app), now_of(app)
    before = await store.get(watch_id)
    if before is None or before.state in s.LOOKED_AFTER:
        return before
    if (there := await store.same(before.subject, before.role, before.event, before.event_words)) is not None and there.id != watch_id:
        return there                    # the same was begun anew meanwhile
    w = await store.move(watch_id, s.ACTIVE, s.PERSON, now, reason="resumed", next_look_at=now)
    if w is not None:
        await timing(app).wake(w.id, 0, w.next_look)
    return w


async def change(app, watch_id: str, *, every_s: int | None = None, wakes: bool | None = None, feed: str | None = None) -> s.Watch | None:
    """`feed`: the company's own news page; empty takes it away."""
    store, now = s.Store.for_app(app), now_of(app)
    values = {k: v for k, v in (("every_s", every_s), ("wakes", wakes)) if v is not None}
    if feed is not None:
        values["feed"] = feed or None
    if not values:
        return await store.get(watch_id)
    w = await store.set(watch_id, now, **values)
    if w is None:
        return None
    if w.state in s.LOOKED_AFTER and (every_s is not None or feed is not None):
        left = max(0, int((w.next_look_at - now).total_seconds())) if w.next_look_at else 0
        wait = 0 if feed else min(every_s, left) if every_s is not None else left
        w = await store.set(watch_id, now, next_look_at=now + timedelta(seconds=wait))
        await timing(app).wake(w.id, wait, w.next_look)
    s.tell_app(w.id, w.state)
    return w


async def until(app, watch_id: str, at: datetime) -> s.Watch | None:
    """Another last day. None: there is none that goes on."""
    store = s.Store.for_app(app)
    w = await store.get(watch_id)
    if w is None or not w.live:
        return None
    w = await store.set(watch_id, now_of(app), until_at=at)
    s.tell_app(watch_id, w.state)
    return w


class Keeper:
    """Once for each tenant after a start: every watch that is looked after has its time (AlsoDue)."""

    def __init__(self, app) -> None:
        self._app, self._done = app, set()

    async def next_at(self) -> datetime | None:
        return None

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if (tenant := tenancy.current_tenant()) in self._done or product_mode(self._app) != "personal":
            return None
        self._done.add(tenant)
        return self._put_back

    async def _put_back(self) -> None:
        store, now = s.Store.for_app(self._app), now_of(self._app)
        known = await timing(self._app).known()
        ended = [w for w in await store.ended(now - AFTERWARDS) if w.ended_by == s.BY_EVENT]
        for w in [*await store.live(), *ended]:
            if w.id not in known and w.state != s.PAUSED:
                wait = max(0, int((w.next_look_at - now).total_seconds())) if w.next_look_at else 0
                await timing(self._app).wake(w.id, wait, w.next_look)
                log.info("watch: its time was put back id=%s", w.id)
