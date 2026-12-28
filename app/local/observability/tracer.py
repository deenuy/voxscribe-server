"""What the engine calls to say what happened, and what keeps it (VOX-OBS-004).

`emit` puts a span on a bounded queue in memory and returns. When the queue is full the new span is
dropped and counted. One background task writes what waits to the tenant's schema; a write that fails
is counted and not repeated. Nothing here raises into its caller, and nothing waits for it.

An engine that keeps no traces (senior care, classroom, a test's bare app) has `NoTracer`.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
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


class Tracer:
    def __init__(self, app, *, size: int = QUEUE_SPANS) -> None:
        self._app, self._size = app, size
        self._waiting: deque[spans.Span] = deque()
        self._some = asyncio.Event()
        self._writing = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._erasing: set[str | None] = set()
        self.dropped = 0            # since the engine started: a full queue, a bad span, a failed write
        self.state = OK

    # ── called on a turn or a run ────────────────────────────────────────────

    def emit(self, *, trace: str, kind: str, status: str = "ok", duration_ms: int = 0,
             started_at: datetime | None = None, **span: Any) -> None:
        """One span that is over. Without `started_at` it ended now."""
        try:
            if len(self._waiting) >= self._size:
                self.dropped += 1
                return
            tenant = None if kind == spans.EVALUATION else tenancy.current_tenant()
            if tenant in self._erasing:
                return
            started = started_at or datetime.now(UTC) - timedelta(milliseconds=max(0, duration_ms))
            self._waiting.append(spans.make(trace=trace, kind=kind, status=status, duration_ms=duration_ms,
                                            started_at=started, tenant=tenant, **span))
            self._some.set()
        except Exception as exc:  # noqa: BLE001 - tracing never changes what it watches
            self.dropped += 1
            log.warning("traces: span lost error=%s", type(exc).__name__)

    def span(self, name: str, kind: str, *, run_id: str, duration_ms: int, status: str,
             attributes: Mapping[str, Any]) -> None:
        """A run's step: the port of app/local/agents/port.py."""
        if not spans.is_id(run_id):
            self.dropped += 1
            return
        self.emit(trace=spans.trace_id(run_id), kind=kind, name=name, status=status, duration_ms=duration_ms,
                  root=kind == spans.RUN, run_id=run_id, attributes={**attributes, "run": run_id})

    # ── the writer ───────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._write_on(), name="trace-writer", context=contextvars.Context())

    async def stop(self) -> None:
        """Write what waits, for at most STOP_S."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            async with asyncio.timeout(STOP_S):
                await self.flush()
        except TimeoutError:
            log.warning("traces: %d spans not written at shutdown", len(self._waiting))

    async def _write_on(self) -> None:
        while True:
            await self._some.wait()
            await asyncio.sleep(GATHER_S)
            await self.flush()

    async def flush(self) -> None:
        """Write everything that waits now."""
        async with self._writing:
            self._some.clear()
            while self._waiting:
                batch = [self._waiting.popleft() for _ in range(min(BATCH, len(self._waiting)))]
                for tenant in dict.fromkeys(s.tenant for s in batch):
                    await self._write(tenant, [s for s in batch if s.tenant == tenant])

    async def _write(self, tenant: str | None, batch: list[spans.Span]) -> None:
        if tenant in self._erasing:
            return
        try:
            with in_scope(tenant):
                await store.add(self._app.state.store.pool, batch)
            self.state = OK
        except Exception as exc:  # noqa: BLE001 - counted, and not tried again
            self.dropped += len(batch)
            self.state = DEGRADED
            log.warning("traces: %d spans not written error=%s", len(batch), type(exc).__name__)

    # ── erase ────────────────────────────────────────────────────────────────

    @contextlib.asynccontextmanager
    async def erasing(self, tenant: str | None):
        """Nothing of `tenant` is written while their rows go, nor afterwards what waited before."""
        self._erasing.add(tenant)
        try:
            async with self._writing:
                self._waiting = deque(s for s in self._waiting if s.tenant != tenant)
            yield
        finally:
            self._erasing.discard(tenant)
