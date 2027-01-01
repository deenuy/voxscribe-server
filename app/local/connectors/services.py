"""Connectors that are services somebody else runs on this machine (VOX-TLS-022 item 12).

The engine is only a client: it never starts, stops or configures one. Each call is a visit: read the
credential from the tenant's encrypted store, connect to the loopback address, read the tool list and
check it against the catalog, make the call, leave. Nothing is held open between visits, so a credential
that was withdrawn or replaced counts from the next call, and a service that comes back is used again
with no restart.

What went wrong is a code, and is remembered for a while so that the same call is not sent again
unchanged: a refused credential until it is replaced or five minutes have passed, too many calls for a
minute, a used-up allowance for an hour and only for the tools that read text. The credential itself is
never kept: a short digest of it tells a new one from the old.

Call it inside the tenant's scope. Logs name the connector, a code and a duration.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.local import cause
from app.local.connectors.catalog import TOOL_CHANGED, Connector, ConnectorTool, problem
from app.local.connectors.supervisor import (
    DEGRADED,
    NOT_INSTALLED,
    NOT_STARTED,
    OFF,
    OK,
    STOPPED_ANSWERING,
    TIMEOUT,
    ConnectorError,
)

log = logging.getLogger("app.local.connectors")

NO_SECRET, KEY_LOST = "no_secret", "key_lost"
REFUSED, WRONG_ADDRESS, NOT_RUNNING = "credential_refused", "wrong_address", "not_running"
TOO_MANY_CALLS, ALLOWANCE_USED = "too_many_calls", "allowance_used"

CHECK_TIMEOUT_S = 10.0
FRESH_S = 300.0                  # how long an answer to "does it work?" is believed
_WAIT_S = {REFUSED: 300.0, WRONG_ADDRESS: 60.0, TOO_MANY_CALLS: 60.0, ALLOWANCE_USED: 3600.0}
_FIRST_WAIT_S, _LONGEST_WAIT_S = 5.0, 60.0

ReadSecret = Callable[[str], Awaitable[str | None]]      # raises ConnectorError with a reason


@dataclass
class _Known:
    credential: str                                       # a digest, to notice a new one
    checked_at: float | None = None
    failures: int = 0
    disabled: dict[str, str] = field(default_factory=dict)
    changed: dict[str, dict] = field(default_factory=dict)      # our name -> what the server says of it now
    remembered: bool = False                              # the approved versions were kept, for a later comparison
    waits: dict[str | None, tuple[str, float]] = field(default_factory=dict)     # tool, or None for all

    def waiting(self, tool: str | None = None) -> str | None:
        """Why `tool` is not to be called now (None: why any tool is not)."""
        now = time.monotonic()
        self.waits = {k: w for k, w in self.waits.items() if w[1] > now}
        keys = (None, tool) if tool is not None else tuple(self.waits)
        return next((self.waits[k][0] for k in keys if k in self.waits), None)


def _ids() -> dict[str, str]:
    """Which turn asks, for the service's own log: two identifiers and no word. It is a service on this machine, or nobody is asked (open_service)."""
    turn = cause.turn_of()
    return {"turn_id": turn, "trace_id": turn.replace("-", "")} if turn else {}


class Services:
    def __init__(self, connectors: Iterable[Connector], addresses: Mapping[str, str],
                 read_secret: ReadSecret, approvals: Any = None) -> None:
        self.connectors = {c.name: c for c in connectors}
        self._addresses, self._read_secret, self._approvals = addresses, read_secret, approvals
        self._known: dict[tuple[str, str | None], _Known] = {}

    # -- what is known -------------------------------------------------------

    async def state(self, name: str, tenant: str | None) -> tuple[str, str]:
        """(ok, degraded or off, reason) with no request. Whether a credential is stored is looked up."""
        try:
            known = self._of(name, tenant, await self._credential(name))
        except ConnectorError as exc:
            return OFF, exc.code
        return _state(known)

    def states(self, name: str) -> list[tuple[str, str]]:
        """What the visits of every tenant found, without naming one. No lookup."""
        return [s for (n, _), k in self._known.items() if n == name and (s := _state(k))[1] != NOT_STARTED]

    async def usable(self, name: str, tool: str, tenant: str | None) -> bool:
        try:
            known = self._of(name, tenant, await self._credential(name))
        except ConnectorError:
            return False
        return known.waiting(tool) is None and tool not in known.disabled

    async def disabled(self, name: str, tenant: str | None) -> tuple[dict[str, str], dict[str, dict]]:
        """(our tools that are not called, and why; what the changed ones say of themselves now). No request."""
        try:
            known = self._of(name, tenant, await self._credential(name))
        except ConnectorError:
            return {}, {}
        return dict(known.disabled), dict(known.changed)

    async def stale(self, name: str, tenant: str | None) -> bool:
        """True when check() would tell something new: never asked, asked long ago, or a wait is over."""
        try:
            known = self._of(name, tenant, await self._credential(name))
        except ConnectorError:
            return False
        return known.waiting() is None and (
            known.checked_at is None or known.failures > 0
            or time.monotonic() - known.checked_at > FRESH_S)

    # -- a visit -------------------------------------------------------------

    async def check(self, name: str, tenant: str | None) -> None:
        """Connect and read the tool list. Never raises: state() has the outcome."""
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_S):
                await self._visit(name, None, {}, tenant)
        except (ConnectorError, TimeoutError):
            pass

    async def call(self, name: str, tool: ConnectorTool, args: Mapping[str, Any],
                   tenant: str | None, timeout_s: float) -> tuple[bool, Any, str]:
        """As Supervisor.call(). The tool runtime bounds it with `timeout_s`."""
        return await self._visit(name, tool, args, tenant, timeout_s)

    def wait(self, name: str, tenant: str | None, tool: ConnectorTool, code: str) -> None:
        """The service answered a call with one of the codes that mean "not again for a while"."""
        known = self._known.get((name, tenant))
        if known is None or code not in _WAIT_S:
            return
        until = time.monotonic() + _WAIT_S[code]
        tools = ([t.name for t in self.connectors[name].tools if t.reads_text]
                 if code == ALLOWANCE_USED else [None])
        known.waits |= {t: (code, until) for t in tools}
        log.warning("connectors: waiting connector=%s reason=%s", name, code)

    async def _visit(self, name: str, tool: ConnectorTool | None, args: Mapping[str, Any],
                     tenant: str | None, timeout_s: float = CHECK_TIMEOUT_S) -> tuple[bool, Any, str]:
        credential = await self._credential(name)
        known, began = self._of(name, tenant, credential), time.monotonic()
        if why := known.waiting(tool.name if tool else None):
            raise ConnectorError(why)
        from app.local.connectors.client import open_service

        answer: tuple[bool, Any, str] = (False, None, "")
        disabled = None
        link = None
        try:
            async with open_service(self._addresses[name], credential) as session:
                link = session.process
                listed = await session.list_tools()
                approved = await self._approvals.digests(name) if self._approvals is not None else {}
                known.disabled = {t.name: why for t in self.connectors[name].tools
                                  if (why := problem(t, listed, approved))}
                known.changed = {t.name: dict(listed[t.remote]) for t in self.connectors[name].tools
                                 if known.disabled.get(t.name) == TOOL_CHANGED}
                disabled = known.disabled.get(tool.name) if tool else None
                if tool is not None and disabled is None:
                    answer = await session.call(tool.remote, args, meta=_ids())
        except asyncio.CancelledError:
            if time.monotonic() - began >= 0.9 * timeout_s:
                self._fail(name, known, TIMEOUT)
            raise
        except Exception as exc:  # noqa: BLE001 - whatever a service did, it is this connector's failure
            link = getattr(exc, "process", link)
            reason = getattr(link, "problem", None) or STOPPED_ANSWERING
            self._fail(name, known, reason)
            raise ConnectorError(reason) from None
        known.checked_at, known.failures = time.monotonic(), 0
        if self._approvals is not None and not known.remembered:
            known.remembered = True
            await self._approvals.keep(name, [listed[t.remote] for t in self.connectors[name].tools if t.name not in known.disabled])
        log.info("connectors: visited connector=%s disabled=%d duration_ms=%d", name,
                 len(known.disabled), (time.monotonic() - began) * 1000)
        if disabled is not None:
            raise ConnectorError(disabled, disabled=True)
        return answer

    def _fail(self, name: str, known: _Known, reason: str) -> None:
        known.failures += 1
        known.checked_at = time.monotonic()
        wait = _WAIT_S.get(reason, min(_FIRST_WAIT_S * 2 ** (known.failures - 1), _LONGEST_WAIT_S))
        known.waits[None] = (reason, time.monotonic() + wait)
        log.warning("connectors: degraded connector=%s reason=%s failures=%d retry_in_s=%d", name,
                    reason, known.failures, wait)

    async def _credential(self, name: str) -> str:
        try:
            import mcp  # noqa: F401 - the optional `connectors` extra
        except ImportError:
            raise ConnectorError(NOT_INSTALLED) from None
        credential = await self._read_secret(name)
        if not credential:
            raise ConnectorError(NO_SECRET)
        return credential

    def _of(self, name: str, tenant: str | None, credential: str) -> _Known:
        """What is known with this credential. A new one starts afresh."""
        digest = hashlib.sha256(credential.encode()).hexdigest()[:16]
        known = self._known.get((name, tenant))
        if known is None or known.credential != digest:
            known = self._known[(name, tenant)] = _Known(digest)
        return known


def _state(known: _Known) -> tuple[str, str]:
    if why := known.waiting():
        return DEGRADED, why
    if known.disabled:
        return DEGRADED, next(iter(known.disabled.values()))
    if known.checked_at is None or known.failures:
        return OFF, NOT_STARTED                    # nothing is known now: the next check finds out
    return OK, OK


def secret_reader(app) -> ReadSecret:
    """The connector's credential from the tenant's encrypted store, the only place it is read from."""
    async def read(name: str) -> str | None:
        from app.local import connector_secrets as store
        from app.local.connector_secrets_keychain import KeychainUnavailable

        try:
            found = await store.read_secret(app, name)
        except store.SecretUnreadable:
            raise ConnectorError(KEY_LOST) from None
        except KeychainUnavailable as exc:
            raise ConnectorError(exc.reason) from None
        return found.secret if found is not None else None
    return read
