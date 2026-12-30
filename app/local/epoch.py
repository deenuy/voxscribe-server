"""How often something was forgotten, as every part of the engine can ask without the database.

A reply, a draft, a lookup and an open conversation note the epoch at which they were begun. Forgetting makes it one higher, so
whatever carries an older one was built with something that may be gone: it is dropped or made again, and never said. The number is
the one of memory_state (migration 069); after a restart it begins at 0 again, and everything that carries one with it.

    now()           the epoch, for the person in scope
    forgetting()    held for as long as a forgetting takes: from before its transaction until the open conversations are clean
    settled()       waits for one that is under way, for a moment. False: it still is
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager

from app.local import tenancy
from app.local.voice.held import History


class Outdated(Exception):
    """Something was forgotten while this was being made, so it is not kept. Whoever made it does it again, from what is left."""


_NOW: dict[str | None, int] = {}
_BUSY: dict[str | None, int] = {}


def now() -> int:
    return _NOW.get(tenancy.current_tenant(), 0)


def is_now(value: int) -> None:
    """The epoch that a transaction has just committed."""
    tenant = tenancy.current_tenant()
    _NOW[tenant] = max(value, _NOW.get(tenant, 0) + 1)


@contextmanager
def forgetting() -> Iterator[None]:
    tenant = tenancy.current_tenant()
    _BUSY[tenant] = _BUSY.get(tenant, 0) + 1
    try:
        yield
    finally:
        _BUSY[tenant] -= 1


def busy() -> bool:
    return _BUSY.get(tenancy.current_tenant(), 0) > 0


async def settled(at_most_s: float = 2.0) -> bool:
    until = time.monotonic() + at_most_s
    while busy():
        if time.monotonic() > until:
            return False
        await asyncio.sleep(0.005)
    return True


History.clock = staticmethod(now)
