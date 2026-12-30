"""A specialist asks a model only while nobody is talking. One call at a time for the whole worker. A call that is under way when a person
begins is given up and made again later: both models share one graphics processor, and a call cannot be paused (as in ask/work/desk.py).

    clock = Clock(minutes)          the time a piece of work may use. Waiting for people is not counted
    await gate.ask(make, clock)     the result of make(), a call that may be cancelled and begun again
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.local.harness.presence import Presence

log = logging.getLogger("app.local.harness.gate")

T = TypeVar("T")
QUIET_S = 20.0          # nobody was there for this long: between two sentences of a conversation nothing is begun
LOOK_S = 0.25


class Clock:
    def __init__(self, minutes: float) -> None:
        self._end, self.waited = time.monotonic() + minutes * 60, 0.0

    def left(self) -> float:
        return self._end + self.waited - time.monotonic()


class Gate:
    def __init__(self, presence: Presence) -> None:
        self._presence, self._one, self.made_way = presence, asyncio.Lock(), 0

    async def _wait(self, clock: Clock) -> None:
        began = time.monotonic()
        while await self._presence.quiet_for() < QUIET_S:
            await asyncio.sleep(LOOK_S * 4)
        clock.waited += time.monotonic() - began

    async def ask(self, make: Callable[[], Awaitable[T]], clock: Clock) -> T:
        async with self._one:
            while True:
                await self._wait(clock)
                began, call = time.monotonic(), asyncio.ensure_future(make())
                try:
                    while not call.done():
                        await asyncio.wait([call], timeout=LOOK_S)
                        if not call.done() and await self._presence.busy():
                            break
                    if call.done():
                        return call.result()
                finally:
                    if not call.done():
                        call.cancel()
                        await asyncio.gather(call, return_exceptions=True)
                self.made_way += 1
                clock.waited += time.monotonic() - began
                log.info("gate: made way for a person times=%d", self.made_way)
