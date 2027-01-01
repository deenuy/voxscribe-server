"""Answers that are being made now. The work belongs to the question and not to the page that shows it, so a reader can
leave, reload or open a second window, and read along from the first event. Kept in memory: the question itself is in
`ask_runs` from the start, and one that a restart cut off is shown there as not finished.

Copied from Bookhound's agent/live.py (Apache License 2.0, see app/local/ask/__init__.py). Here the work is a task on
the engine's event loop and not a thread, and stopping cancels it, a model call that is under way included.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable

from app.local import tenancy
from app.local.errors import ConflictError

log = logging.getLogger("app.local.ask.live")

KEEP_SECONDS = 120      # an answer that has just ended can still be read along, so nothing is lost between two requests
HEARTBEAT_S = 10


class Live:
    def __init__(self, tenant: str | None, run: str) -> None:
        self.tenant, self.id, self.start, self.end = tenant, run, time.monotonic(), None
        self.events: list[dict] = []
        self.task: asyncio.Task | None = None
        self.answered = False           # what is still being made are only questions to ask next
        self._news = asyncio.Event()

    def emit(self, e: dict) -> None:
        self.events.append(e)
        self.answered = self.answered or e["type"] == "done"
        self._tell()

    def finish(self) -> None:
        self.end = time.monotonic()
        self._tell()

    def _tell(self) -> None:
        news, self._news = self._news, asyncio.Event()
        news.set()

    async def read(self) -> AsyncIterator[str]:
        """Server-sent events from the first one. The time so far goes with "started", for the clock on the page."""
        seen = 0
        while True:
            news = self._news
            if seen < len(self.events):
                e = self.events[seen]
                seen += 1
                if e["type"] == "started":
                    e = e | {"ms": int((time.monotonic() - self.start) * 1000)}
                yield f"event: {e['type']}\ndata: {json.dumps(e, default=str)}\n\n"
            elif self.end is not None:
                return
            else:
                try:
                    await asyncio.wait_for(news.wait(), HEARTBEAT_S)
                except TimeoutError:
                    yield ": still working\n\n"      # keeps a proxy from closing a slow local model


class Answers:
    """One for the engine (`app.state.ask_live`)."""

    def __init__(self) -> None:
        self._runs: dict[str, Live] = {}
        self.taking = asyncio.Lock()        # one message that has an id of its own is looked up and begun at a time, so the same one twice at once is one run

    @classmethod
    def of(cls, app) -> Answers:
        found = getattr(app.state, "ask_live", None)
        if found is None:
            found = app.state.ask_live = cls()
        return found

    def begin(self, run: str, work: Callable[[Live], Awaitable[None]]) -> Live:
        """Start the work as a task of its own, in the caller's tenant."""
        for old in [k for k, r in self._runs.items() if r.end and time.monotonic() - r.end > KEEP_SECONDS]:
            del self._runs[old]
        for other in self._runs.values():
            if other.tenant == tenancy.current_tenant() and other.answered and other.end is None:
                other.task.cancel()     # a new question is waiting for the model that is thinking of what to ask next
        if run in self._runs:
            raise ConflictError("this id is in use")        # somebody else's: the caller's own was found before
        live = self._runs[run] = Live(tenancy.current_tenant(), run)

        async def go() -> None:
            try:
                await work(live)
            except asyncio.CancelledError:
                log.info("ask: stopped run=%s", run)
            finally:
                live.finish()
        live.task = asyncio.create_task(go())
        return live

    @staticmethod
    def told_again(run: str, events: list[dict]) -> Live:
        """A run that is over, for a reader that missed it: these events, and no work."""
        live = Live(tenancy.current_tenant(), run)
        live.events = events
        live.finish()
        return live

    def find(self, run: str) -> Live | None:
        """Somebody else's answer does not exist."""
        live = self._runs.get(run)
        return live if live and live.tenant == tenancy.current_tenant() else None

    def to_its_end(self, run: str) -> Live | None:
        """One that is being made, or that said how it ended. One that was stopped says nothing, and who reads it would wait for its end again and again."""
        live = self.find(run)
        return live if live and (live.end is None or any(e["type"] in ("done", "error") for e in live.events)) else None

    def of_threads(self, threads: Iterable[str]) -> list[str]:
        """The answers of these conversations that are being made now, in the caller's tenant."""
        wanted = set(threads)
        return [k for k, r in self._runs.items() if r.end is None and r.tenant == tenancy.current_tenant()
                and any(e["type"] == "started" and e["threadId"] in wanted for e in r.events[:1])]

    def busy(self) -> bool:
        """Whether somebody waits for an answer now. Work in the background makes way for it (app/local/ask/work/desk.py)."""
        return any(r.end is None and not r.answered for r in self._runs.values())

    async def stop(self, run: str) -> bool:
        live = self.find(run)
        if live is None or live.end is not None:
            return False
        live.task.cancel()
        await asyncio.wait([live.task])
        live.finish()               # a task cancelled before its first step never came to say so
        return True

    async def forget(self, tenant: str | None) -> None:
        """Nothing of this tenant goes on, and nothing of theirs is held."""
        theirs = [r for r in self._runs.values() if r.tenant == tenant]
        for live in theirs:
            live.task.cancel()
        await asyncio.gather(*(r.task for r in theirs), return_exceptions=True)
        for live in theirs:
            live.finish()
            self._runs.pop(live.id, None)

    async def close(self) -> None:
        for tenant in {r.tenant for r in self._runs.values()}:
            await self.forget(tenant)
