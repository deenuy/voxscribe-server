"""The tool server processes: one per connector and tenant (VOX-TLS-022).

A process is started by the first call that needs it, kept while it is used, and stopped when it has
been idle. One that fails is started again after a delay that grows with each failure in a row; until
it works its connector is degraded, and a due retry is made here, so it recovers with nobody asking.
Nothing here runs at engine start-up, and close() leaves no process behind.

Before each call the server's own list is read and checked against the catalog, so a tool that changed
since it was approved is disabled before it can be used (catalog.problem).

Logs name the connector, a state, a reason code and a duration: never an argument, a result or anything
a server said.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.local.connectors.catalog import Connector, ConnectorTool, problem

if TYPE_CHECKING:
    from app.local.connectors.client import Session

log = logging.getLogger("app.local.connectors")

OK, DEGRADED, OFF = "ok", "degraded", "off"
NOT_CONFIGURED, NOT_INSTALLED, NOT_STARTED = "not_configured", "not_installed", "not_started"
CLOSED, FAILED_TO_START, START_TIMEOUT = "closed", "failed_to_start", "start_timeout"
STOPPED_ANSWERING, TIMEOUT, TOO_LARGE = "stopped_answering", "timeout", "result_too_large"

ROOT = str(Path(__file__).resolve().parents[3])      # the directory that holds the `app` package
START_TIMEOUT_S = 10.0
IDLE_S = 300.0
SWEEP_S = 5.0
MAX_BACKOFF_S = 300.0


class ConnectorError(Exception):
    """The call was not served. A code; `disabled` when the tool itself may not be used."""

    def __init__(self, code: str, *, disabled: bool = False) -> None:
        super().__init__(code)
        self.code, self.disabled = code, disabled


@dataclass
class _Slot:
    connector: Connector
    tenant: str | None
    session: Session | None = None
    stop: asyncio.Event | None = None          # of the session above
    starting: asyncio.Task | None = None
    state: str = OFF
    reason: str = NOT_STARTED
    disabled: dict[str, str] = field(default_factory=dict)      # engine tool name -> reason
    failures: int = 0
    retry_at: float = 0.0
    in_use: int = 0
    last_used: float = 0.0


class Supervisor:
    def __init__(self, connectors: Iterable[Connector], env: Mapping[str, str], *,
                 command: Callable[[Connector], list[str]] | None = None,
                 idle_s: float = IDLE_S, start_timeout_s: float = START_TIMEOUT_S,
                 sweep_s: float = SWEEP_S, max_bytes: int | None = None) -> None:
        self.connectors = {c.name: c for c in connectors}
        self._env = env
        self._command = command or (lambda c: [sys.executable, "-m", c.module])
        self._idle_s, self._start_timeout_s, self._sweep_s = idle_s, start_timeout_s, sweep_s
        self._limits = {} if max_bytes is None else {"max_bytes": max_bytes}
        self._slots: dict[tuple[str, str | None], _Slot] = {}
        self._tasks: set[asyncio.Task] = set()         # one per live process
        self._adopted: set[asyncio.Task] = set()
        self._sweeper: asyncio.Task | None = None
        self._closed = False

    # -- what is known -------------------------------------------------------

    def off_reason(self, name: str) -> str | None:
        """Why this connector cannot run on this engine at all; None when it can."""
        if any(not self._env.get(var) for var in self.connectors[name].env):
            return NOT_CONFIGURED
        try:
            import mcp  # noqa: F401 - the optional `connectors` extra
        except ImportError:
            return NOT_INSTALLED
        return CLOSED if self._closed else None

    def state(self, name: str, tenant: str | None) -> tuple[str, str]:
        """(ok, degraded or off, reason code) from what is already known. Starts nothing."""
        if reason := self.off_reason(name):
            return OFF, reason
        slot = self._slots.get((name, tenant))
        return (slot.state, slot.reason) if slot is not None else (OFF, NOT_STARTED)

    def states(self, name: str) -> list[tuple[str, str]]:
        """The states of every tenant's process of this connector, without naming a tenant."""
        return [(s.state, s.reason) for (n, _), s in self._slots.items() if n == name]

    def usable(self, name: str, tool: str, tenant: str | None) -> bool:
        """False when the connector is off, its server is failing, or this tool is disabled. One
        that has not been tried yet counts as usable: the first call finds out."""
        if self.off_reason(name) is not None:
            return False
        slot = self._slots.get((name, tenant))
        return slot is None or (slot.failures == 0 and tool not in slot.disabled)

    # -- using a server ------------------------------------------------------

    async def check(self, name: str, tenant: str | None) -> None:
        """Start the server when it is not running, and read its list. Never raises; state() has the
        outcome."""
        if self.off_reason(name) is not None:
            return
        slot = self._slot(name, tenant)
        try:
            session = await self._session(slot)
            async with asyncio.timeout(self._start_timeout_s):
                await self._verify(slot, session)
            self._works(slot)
        except ConnectorError:
            pass
        except Exception:  # noqa: BLE001 - whatever a server did, it is this connector's failure
            self._fail(slot, self._why(slot, session))

    async def call(self, name: str, tool: ConnectorTool, args: Mapping[str, Any],
                   tenant: str | None, timeout_s: float) -> tuple[bool, Any, str]:
        """One call: (failed, structured content, text). Raises ConnectorError when the server did
        not serve it. The caller bounds the whole of it with `timeout_s` (the tool runtime does);
        it is passed so that a cancel at that limit is told from a person's own cancel."""
        if reason := self.off_reason(name):
            raise ConnectorError(reason)
        slot, started = self._slot(name, tenant), time.monotonic()
        slot.in_use += 1
        session = None
        try:
            session = await self._session(slot)
            await self._verify(slot, session)
            if reason := slot.disabled.get(tool.name):
                self._works(slot)
                raise ConnectorError(reason, disabled=True)
            answer = await session.call(tool.remote, args)
            self._works(slot)
            return answer
        except ConnectorError:
            raise
        except asyncio.CancelledError:
            if time.monotonic() - started >= 0.9 * timeout_s:
                self._fail(slot, TIMEOUT)
            elif session is not None and slot.session is session and slot.in_use == 1:
                self._retire(slot)             # it may still be working on what nobody wants
            raise
        except Exception:  # noqa: BLE001 - see check()
            reason = self._why(slot, session)
            self._fail(slot, reason)
            raise ConnectorError(reason) from None
        finally:
            slot.in_use -= 1
            slot.last_used = time.monotonic()

    def degrade(self, name: str, tenant: str | None, reason: str) -> None:
        """The server answered, and its answer was that what it serves cannot be reached."""
        self._fail(self._slot(name, tenant), reason)

    def adopt(self, tasks: Iterable[asyncio.Task]) -> None:
        """Work begun for a caller that may not wait for it: close() ends it."""
        for task in tasks:
            self._adopted.add(task)
            task.add_done_callback(self._adopted.discard)

    async def close(self) -> None:
        """Stop every process and wait for it. Nothing starts afterwards."""
        self._closed = True
        starting = [s.starting for s in self._slots.values() if s.starting is not None]
        adopted = list(self._adopted)
        for task in (*starting, *adopted, *([self._sweeper] if self._sweeper else [])):
            task.cancel()
        for slot in self._slots.values():
            self._retire(slot)
        tasks = [*starting, *adopted, *self._tasks]
        while tasks:                            # a start that was cancelled ends its own task
            await asyncio.gather(*tasks, return_exceptions=True)
            tasks = [t for t in self._tasks if not t.done()]
        if self._slots:
            log.info("connectors: stopped count=%d", len(self._slots))

    # -- the life of a process -----------------------------------------------

    def _slot(self, name: str, tenant: str | None) -> _Slot:
        slot = self._slots.get((name, tenant))
        if slot is None:
            slot = self._slots[(name, tenant)] = _Slot(self.connectors[name], tenant)
        if self._sweeper is None and not self._closed:
            self._sweeper = asyncio.create_task(self._sweep())
        return slot

    async def _session(self, slot: _Slot) -> Session:
        if slot.session is not None and not slot.session.process.ended.is_set():
            return slot.session
        if slot.session is not None:
            self._fail(slot, self._why(slot, slot.session))        # it died between two calls
        if slot.starting is None:
            if time.monotonic() < slot.retry_at:
                raise ConnectorError(slot.reason)
            slot.starting = asyncio.create_task(self._start(slot))
        # Shielded: a caller that gives up does not stop a start that the next one can use.
        return await asyncio.shield(slot.starting)

    async def _start(self, slot: _Slot) -> Session:
        ready: asyncio.Future = asyncio.get_running_loop().create_future()
        stop, began = asyncio.Event(), time.monotonic()
        task = asyncio.create_task(self._own(slot.connector, ready, stop))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        try:
            async with asyncio.timeout(self._start_timeout_s):
                slot.session = await ready
        except (Exception, asyncio.CancelledError) as exc:
            task.cancel()
            if isinstance(exc, asyncio.CancelledError):
                raise
            reason = START_TIMEOUT if isinstance(exc, TimeoutError) else (
                exc.code if isinstance(exc, ConnectorError) else FAILED_TO_START)
            self._fail(slot, reason)
            raise ConnectorError(reason) from None
        finally:
            slot.starting = None
        slot.stop, slot.last_used = stop, time.monotonic()
        log.info("connectors: started connector=%s duration_ms=%d", slot.connector.name,
                 (time.monotonic() - began) * 1000)
        return slot.session

    async def _own(self, connector: Connector, ready: asyncio.Future, stop: asyncio.Event) -> None:
        """Holds one session open from start to stop: the SDK needs both in the same task."""
        from app.local.connectors.client import open_session

        try:
            async with open_session(self._command(connector), cwd=ROOT,
                                    env={var: self._env[var] for var in connector.env},
                                    **self._limits) as session:
                if not ready.done():
                    ready.set_result(session)
                await stop.wait()
        except Exception as exc:  # noqa: BLE001 - reported to the one who asked for the start
            process = getattr(exc, "process", None)
            code = process.exit_code if process is not None else None
            if not ready.done():
                ready.set_exception(ConnectorError(
                    connector.exit_reasons.get(code, FAILED_TO_START)))

    async def _verify(self, slot: _Slot, session: Session) -> None:
        listed = await session.list_tools()
        found = {t.name: why for t in slot.connector.tools if (why := problem(t, listed))}
        for tool, why in found.items():
            if slot.disabled.get(tool) != why:
                log.warning("connectors: tool disabled connector=%s tool=%s reason=%s",
                            slot.connector.name, tool, why)
        slot.disabled = found

    def _works(self, slot: _Slot) -> None:
        """The server answered. A disabled tool is still a fault to show; its others work."""
        slot.failures, slot.retry_at = 0, 0.0
        why = next(iter(slot.disabled.values()), None)
        slot.state, slot.reason = (DEGRADED, why) if why else (OK, OK)

    def _why(self, slot: _Slot, session: Session | None) -> str:
        if session is None:
            return FAILED_TO_START
        if session.process.too_large:
            return TOO_LARGE
        return slot.connector.exit_reasons.get(session.process.exit_code, STOPPED_ANSWERING)

    def _fail(self, slot: _Slot, reason: str) -> None:
        """Degraded, its process gone. The first failure may be retried at once (a read may be, once:
        VOX-AGT-005 item 8); after that each delay is twice the one before."""
        self._retire(slot)
        slot.failures += 1
        delay = 0.0 if slot.failures == 1 else min(2.0 ** (slot.failures - 1), MAX_BACKOFF_S)
        slot.retry_at = time.monotonic() + delay
        slot.state, slot.reason = DEGRADED, reason
        log.warning("connectors: degraded connector=%s reason=%s failures=%d retry_in_s=%d",
                    slot.connector.name, reason, slot.failures, delay)

    def _retire(self, slot: _Slot) -> None:
        if slot.stop is not None:
            slot.stop.set()
        slot.session = slot.stop = None

    async def _sweep(self) -> None:
        """Stops what is idle and retries what is degraded and due."""
        while True:
            await asyncio.sleep(self._sweep_s)
            now = time.monotonic()
            for slot in list(self._slots.values()):
                if slot.in_use or slot.starting is not None:
                    continue
                if slot.session is not None:
                    if now - slot.last_used >= self._idle_s:
                        log.info("connectors: idle, stopped connector=%s", slot.connector.name)
                        self._retire(slot)
                elif slot.failures and now >= slot.retry_at:
                    await self.check(slot.connector.name, slot.tenant)
