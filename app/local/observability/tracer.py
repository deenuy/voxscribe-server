"""What the engine calls to say what happened, and what keeps it (VOX-OBS-004).

`emit` puts a span on a bounded queue in memory and returns. When the queue is full the new span is
dropped and counted. One background task writes what waits to the tenant's schema; a write that fails
is counted and not repeated. Nothing here raises into its caller, and nothing waits for it. The queue and
its writer are `Writer`, which the ledger of AI usage has too (app/local/usage/ledger.py).

An engine that keeps no traces (senior care, classroom, a test's bare app) has `NoTracer`.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import threading
import time
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from app.local import tenancy
from app.local.observability import spans, store

log = logging.getLogger("app.local.observability")

QUEUE_SPANS = 2_000
BATCH = 200
GATHER_S = 0.25                 # one write for what belongs together
STOP_S = 2.0                    # how long shutdown waits for the last write

OFF, OK, DEGRADED = "off", "ok", "degraded"


def in_scope(tenant: str | None):
    return tenancy.tenant_scope(tenant) if tenant else contextlib.nullcontext()


class NoTracer:
    state, dropped = OFF, 0

    def emit(self, **_: Any) -> None:
        return None


_NONE = NoTracer()


def tracer(app) -> NoTracer | Tracer:
    return getattr(getattr(app, "state", None), "tracer", None) or _NONE


class Writer:
    """A bounded queue in memory and one task that writes it to each tenant's schema, for records that must never
    slow or break what they are about. What does not fit in the queue, or cannot be written, is dropped and counted.
    `put` may be called from any thread: a model is asked on a worker thread.

    A record has a `tenant`. A subclass says how a batch is written."""

    keeps = "records"               # what the log calls them
    gather_s = GATHER_S

    def __init__(self, app, *, size: int = QUEUE_SPANS) -> None:
        self._app, self._size = app, size
        self._waiting: deque[Any] = deque()
        self._some = asyncio.Event()
        self._writing = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: int | None = None
        self._queue = threading.Lock()                  # held for a moment, never over an await
        self._erasing: set[str | None] = set()
        self._erased: dict[str | None, float] = {}      # tenant -> when, by the monotonic clock
        self.dropped = 0            # since the engine started: a full queue, a bad record, a failed write
        self.state = OK

    async def write(self, batch: list[Any]) -> None:
        """Store the records of one tenant, whose scope this runs in."""
        raise NotImplementedError

    # ── called on a turn, a run or a worker thread ───────────────────────────

    def put(self, record: Any) -> None:
        with self._queue:
            if len(self._waiting) >= self._size:
                self.dropped += 1
                return
            if record.tenant in self._erasing:
                return
            self._waiting.append(record)
        if self._loop is None or threading.get_ident() == self._thread:
            self._some.set()
            return
        with contextlib.suppress(RuntimeError):         # the loop is closed: stop() has written what it could
            self._loop.call_soon_threadsafe(self._some.set)

    def erased_since(self, tenant: str | None, began: float) -> bool:
        """Whether this tenant's data was erased after `began` (time.monotonic()), or is being erased now. Work that
        was under way then must leave no record afterwards."""
        return tenant in self._erasing or self._erased.get(tenant, float("-inf")) >= began

    # ── the writer ───────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._task is None:
            self._loop, self._thread = asyncio.get_running_loop(), threading.get_ident()
            self._task = asyncio.create_task(self._write_on(), name=f"{self.keeps}-writer", context=contextvars.Context())

    async def stop(self) -> None:
        """Write what waits, for at most STOP_S."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            async with asyncio.timeout(STOP_S):
                await self.flush()
        except TimeoutError:
            log.warning("%s: %d not written at shutdown", self.keeps, len(self._waiting))

    async def _write_on(self) -> None:
        while True:
            await self._some.wait()
            await asyncio.sleep(self.gather_s)
            await self.flush()

    async def flush(self) -> None:
        """Write everything that waits now."""
        async with self._writing:
            self._some.clear()
            while self._waiting:
                with self._queue:
                    batch = [self._waiting.popleft() for _ in range(min(BATCH, len(self._waiting)))]
                for tenant in dict.fromkeys(r.tenant for r in batch):
                    await self._write(tenant, [r for r in batch if r.tenant == tenant])

    async def _write(self, tenant: str | None, batch: list[Any]) -> None:
        if tenant in self._erasing:
            return
        try:
            with in_scope(tenant):
                await self.write(batch)
            self.state = OK
        except Exception as exc:  # noqa: BLE001 - counted, and not tried again
            self.dropped += len(batch)
            self.state = DEGRADED
            log.warning("%s: %d not written error=%s", self.keeps, len(batch), type(exc).__name__)

    # ── erase ────────────────────────────────────────────────────────────────

    @contextlib.asynccontextmanager
    async def erasing(self, tenant: str | None):
        """Nothing of `tenant` is written while their rows go, nor afterwards what waited before."""
        self._erasing.add(tenant)
        try:
            async with self._writing:
                with self._queue:
                    self._waiting = deque(r for r in self._waiting if r.tenant != tenant)
            yield
        finally:
            self._erased[tenant] = time.monotonic()
            self._erasing.discard(tenant)


class Tracer(Writer):
    keeps = "traces"

    def emit(self, *, trace: str, kind: str, status: str = "ok", duration_ms: int = 0,
             started_at: datetime | None = None, words: tuple[Any, Any] | None = None, **span: Any) -> None:
        """One span that is over. Without `started_at` it ended now. `words`: what went into it and what came out, for a viewer on this machine
        (langfuse.py). They are no part of the record here, which holds none."""
        try:
            tenant = None if kind == spans.EVALUATION else tenancy.current_tenant()
            started = started_at or datetime.now(UTC) - timedelta(milliseconds=max(0, duration_ms))
            made = spans.make(trace=trace, kind=kind, status=status, duration_ms=duration_ms, started_at=started, tenant=tenant, **span)
            self.put(made)
            if kind != spans.EVALUATION and (out := getattr(self._app.state, "langfuse", None)) is not None:
                out.told(made, words)
        except Exception as exc:  # noqa: BLE001 - tracing never changes what it watches
            self.dropped += 1
            log.warning("traces: span lost error=%s", type(exc).__name__)

    def span(self, name: str, kind: str, *, run_id: str, duration_ms: int, status: str,
             attributes: Mapping[str, Any], words: tuple[Any, Any] | None = None) -> None:
        """A run's step: the port of app/local/agents/port.py."""
        if not spans.is_id(run_id):
            self.dropped += 1
            return
        self.emit(trace=spans.trace_id(run_id), kind=kind, name=name, status=status, duration_ms=duration_ms,
                  root=kind == spans.RUN, run_id=run_id, attributes={**attributes, "run": run_id}, words=words)

    async def write(self, batch: list[spans.Span]) -> None:
        await store.add(self._app.state.store.pool, batch)
