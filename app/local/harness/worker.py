"""The loop of the worker: take the oldest piece of work, keep its lease, do it, hand in the result (docs/career-scout.md).

    a crash             the lease runs out, the next worker takes the row and goes on after the last step that was stored
    a stop (SIGTERM)    the row goes back at once, with its steps
    an error            it is tried again a minute later, three times in all. A Fault that says so is not tried again
    a cancel            seen at the next beat, within a quarter of a minute
    work taken back     the same: the beat finds that it is not this worker's any more

One piece of work at a time. Logs hold identifiers, codes and counts, and no word of the person or of a page.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass

from app.local import tenancy
from app.local.harness import tasks as t
from app.local.harness.gate import Clock, Gate
from app.local.harness.presence import Presence
from app.local.harness.spec import AgentSpec
from app.local.observability import trace as traces

log = logging.getLogger("app.local.harness.worker")

IDLE_S, SAY_S, AGAIN_S = 2.0, 20.0, 60


class Fault(Exception):
    """It did not work, for a reason that has a code. Not `again`: trying at once would give the same."""

    def __init__(self, code: str, *, again: bool = False) -> None:
        super().__init__(code)
        self.code, self.again = code, again


@dataclass
class Context:
    """What one piece of work is given."""

    app: object
    task: t.Task
    spec: AgentSpec
    clock: Clock
    gate: Gate
    note: Callable[..., Awaitable[None]]        # (step, progress, memory_version=None)


Do = Callable[[Context], Awaitable[t.AgentResult]]


class Worker:
    def __init__(self, app, agents: Mapping[str, tuple[AgentSpec, Do]], *, name: str = "worker", version: str = "") -> None:
        self._app, self._agents, self._name, self._version = app, agents, name, version
        self._store, self._gate = t.Tasks.for_app(app), Gate(Presence(app.state.store.pool))
        self.me = uuid.uuid4()

    async def forever(self, tenants: Callable[[], Awaitable[Sequence[str | None]]], *, leave: Callable[[], bool] = lambda: False) -> None:
        """Until it is cancelled, or `leave` says so between two pieces of work."""
        said = float("-inf")
        while not leave():
            worked = False
            try:
                if time.monotonic() - said > SAY_S:
                    said = time.monotonic()
                    await self._store.here(self._name, self._version)
                for tenant in await tenants():
                    with tenancy.tenant_scope(tenant) if tenant else nullcontext():
                        worked = await self.once() or worked
            except Exception as exc:  # noqa: BLE001 - the database is away for a moment: the next look finds it or not
                log.warning("worker: could not look for work error=%s", type(exc).__name__)
                await asyncio.sleep(10)
            if not worked:
                await asyncio.sleep(IDLE_S)

    async def once(self) -> bool:
        """One piece of work, if there is one."""
        task = await self._store.claim(list(self._agents), self.me)
        if task is None:
            return False
        if task.attempts > t.MOST_TRIES:
            await self._store.end(task.id, self.me, t.FAILED, "cut_off")
            log.warning("worker: given up id=%s agent=%s", task.id, task.agent)
            return True
        log.info("worker: begins id=%s agent=%s attempt=%d", task.id, task.agent, task.attempts)
        spec, do = self._agents[task.agent]
        work = asyncio.create_task(self._do(task, spec, do))
        beat = asyncio.create_task(self._beat(task, work))
        try:
            result = await work
            handed = await self._store.finish(task.id, self.me, result)
            log.info("worker: done id=%s status=%s items=%d handed_in=%s", task.id, result.status, len(result.items), handed)
        except asyncio.CancelledError:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            if beat.done() and not beat.cancelled():        # the beat ended the work: cancelled, or not this worker's any more
                await self._store.end(task.id, self.me, t.CANCELLED, "cancelled")
                log.info("worker: stopped id=%s", task.id)
                return True
            await asyncio.shield(self._store.let_go(task.id, self.me, tried=False))
            raise
        except Exception as exc:  # noqa: BLE001 - its row says so, and the next piece of work goes on
            code, again = (exc.code, exc.again) if isinstance(exc, Fault) else (type(exc).__name__, True)
            log.warning("worker: failed id=%s attempt=%d error=%s", task.id, task.attempts, code, exc_info=not isinstance(exc, Fault))
            if again and task.attempts < t.MOST_TRIES:
                await self._store.let_go(task.id, self.me, after_s=AGAIN_S * task.attempts, error=code)
            else:
                await self._store.end(task.id, self.me, t.FAILED, code)
        finally:
            beat.cancel()
            await asyncio.gather(beat, return_exceptions=True)
        return True

    async def _do(self, task: t.Task, spec: AgentSpec, do: Do) -> t.AgentResult:
        async def note(step: str, progress: dict, memory_version: int | None = None) -> None:
            if not await self._store.note(task.id, self.me, step, progress, memory_version):
                raise Fault("lost")
        async with traces.job(self._app, f"agent.{task.agent}", of=task.id):
            return await do(Context(self._app, task, spec, Clock(spec.budget.minutes), self._gate, note))

    async def _beat(self, task: t.Task, work: asyncio.Task) -> None:
        """Ends when the work has to stop, and stops it. A database that is away for a moment is waited for: until the lease is over, it is
        this worker's anyway."""
        missed = 0
        while True:
            await asyncio.sleep(t.BEAT_S)
            try:
                stop = await self._store.beat(task.id, self.me)
                await self._store.here(self._name, self._version)
                missed = 0
            except Exception:  # noqa: BLE001
                missed += 1
                stop = None if missed * t.BEAT_S >= t.LEASE_S else False
            if stop is not False:
                work.cancel()
                return
