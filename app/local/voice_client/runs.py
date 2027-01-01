"""The answers that a conversation still waits for (VOX-AGT-010, VOX-RPL-013).

A question for the library, or other background work, is answered with "I'll look" and the answer comes 10 to 40 s later. The engine used to
say it on its own device. Here the client does: it remembers the runs that its open conversation started, hears that one ended, and has its
line said as soon as nobody is talking. The engine gives the line once, only for a conversation that is still open, and decides its words.

    begun(run, conversation)    the engine handed a turn's request to a run
    happened(run)               an event says that something became of it. Events can be lost, so it is also asked for every ASK_S
    owes()                      the conversation stays open: an answer is owed, for WAIT_S at most
    waiting                     there is a run of this conversation whose end was not said

After WAIT_S one line says that it takes longer. The run goes on, and its answer is still said if the conversation is open then.
No request and no answer is logged.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

log = logging.getLogger("app.local.voice_client")

WAIT_S = 60.0                   # six of them took 7 to 29 s
ASK_S = 3.0
ENDED = ("finished", "failed")
ASKS = "waiting_approval"
GONE = ("cancelled", "delivered")


class Runs:
    """`say(run, late)` says the engine's line for it, when it can be said; True when it was. `delegate` knows the conversation and asks the engine."""

    def __init__(self, delegate, say: Callable[[str, bool], Awaitable[bool]]) -> None:
        self._delegate, self._say = delegate, say
        self._until: dict[str, float] = {}
        self._news: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    @property
    def waiting(self) -> bool:
        return bool(self._tasks)

    def owes(self) -> bool:
        return bool(self._until)            # each goes when its answer, or that it takes longer, was said

    def begun(self, run_id: str, conversation: str | None) -> None:
        if not conversation or run_id in self._tasks:
            return
        self._until[run_id], self._news[run_id] = time.monotonic() + WAIT_S, asyncio.Event()
        task = self._tasks[run_id] = asyncio.create_task(self._follow(run_id, conversation), name="run-answer")
        task.add_done_callback(lambda t: self._over(run_id, t))

    def happened(self, run_id) -> None:
        if (news := self._news.get(run_id)) is not None:
            news.set()

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _over(self, run_id: str, task: asyncio.Task) -> None:
        for kept in (self._until, self._news, self._tasks):
            kept.pop(run_id, None)
        if not task.cancelled() and task.exception() is not None:
            log.error("client: a run's answer could not be followed error=%s", type(task.exception()).__name__)

    async def _follow(self, run_id: str, conversation: str) -> None:
        news, late = self._news[run_id], False
        while self._delegate.conversation == conversation:
            try:
                async with asyncio.timeout(max(0.0, min(ASK_S, self._until.get(run_id, 0.0) - time.monotonic()) if not late else ASK_S)):
                    await news.wait()
            except TimeoutError:
                pass
            news.clear()
            state = await self._delegate.run_state(run_id)
            if self._delegate.conversation != conversation or state in GONE:
                break                           # nobody waits for it here, or a turn has told it already
            if state in ENDED or state == ASKS:
                said = await self._say(run_id, False)
                log.info("client: a run ended state=%s said=%s", state, said)
                break
            if not late and time.monotonic() >= self._until[run_id]:
                late = True
                said = await self._say(run_id, True)        # the conversation stays open until this is said
                self._until.pop(run_id, None)
                log.info("client: a run takes long, said=%s", said)
