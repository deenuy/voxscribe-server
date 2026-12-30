"""A specialist asks a model only while nobody is talking. One call at a time for the whole worker. A call that is under way when a person
begins is given up and made again later: both models share one graphics processor, and a call cannot be paused (as in ask/work/desk.py).

    clock = Clock(minutes)          the time a piece of work may use. Waiting for people is not counted
    await gate.ask(make, clock)     the result of make(), a call that may be cancelled and begun again. TimeoutError: people talked for hours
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
MOST_WAIT_S = 2 * 3_600.0


class Clock:
    def __init__(self, minutes: float) -> None:
        self._end, self.waited, self._last = time.monotonic() + minutes * 60, 0.0, time.monotonic() + MOST_WAIT_S

    def left(self) -> float:
        return self._end + self.waited - time.monotonic()

    def waits_no_more(self) -> bool:
        """People talked for hours. What is left is then done without a model, or the next time."""
        return time.monotonic() > self._last


class Gate:
    def __init__(self, presence: Presence) -> None:
        self._presence, self._one, self.made_way = presence, asyncio.Lock(), 0

    async def _wait(self, clock: Clock) -> None:
        began = time.monotonic()
        while await self._presence.quiet_for() < QUIET_S:
            if clock.waits_no_more():
                raise TimeoutError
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
