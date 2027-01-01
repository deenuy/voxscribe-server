"""The rows of egress_log (migration 084): one before a call is made, and how it ended afterwards.

`before` is waited for, in the tenant's scope, and raises when the row is not there. `after` is written beside the work: nobody waits for it,
and a row without an outcome says that it is not known how the call ended. Work of the engine itself, with nobody in scope, is kept in the
engine's own schema.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import logging
import time
import uuid
from dataclasses import dataclass, field

from app.local import cause, tenancy
from app.local.egress import rules
from app.local.egress.words import MOST_CHARS

log = logging.getLogger("app.local.egress")

WRITE_S = 2.0                   # how long a call waits for its row
NOT_AGAIN_S = 3.0               # after one that could not be written the next ones are refused at once: a search has more than one way out, and nobody waits for each
ANSWERED, FAILED, STOPPED = "answered", "failed", "stopped"
REMOVED = "[removed]"


@dataclass
class Row:
    kind: str                   # web_search, page, maps, ...: what it is for
    to: str                     # the host, or who is behind the service that asks for us
    sent: str
    method: str = ""
    address: str = ""
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    outcome: str = ANSWERED
    status: int | None = None
    error: str | None = None
    began: float = field(default_factory=time.monotonic)


def _scope():
    return tenancy.system_scope() if tenancy.current() is None else contextlib.nullcontext()


class Book:
    def __init__(self, app) -> None:
        self._app = app
        self._writing: set[asyncio.Task] = set()
        self._shut_until = 0.0

    async def _do(self, sql: str, params: tuple) -> int:
        with _scope():
            async with self._app.state.store.pool.connection() as conn:
                done = await conn.execute(sql, params)
                await conn.commit()
                return done.rowcount

    async def before(self, row: Row) -> None:
        if time.monotonic() < self._shut_until:
            raise ConnectionError("the book could not be written a moment ago")
        try:
            await self._written(row)
        except Exception:
            self._shut_until = time.monotonic() + NOT_AGAIN_S
            raise
        row.began = time.monotonic()

    async def _written(self, row: Row) -> None:
        because = cause.current()
        async with asyncio.timeout(WRITE_S):
            await self._do(
                "INSERT INTO egress_log (id, tenant, kind, destination, method, address, sent, chars, digest, cause, cause_ref, session_id, turn_id, test, allowed_by_rule)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (row.id, tenancy.current_tenant(), row.kind, row.to[:300], row.method or None, row.address or None, row.sent[:MOST_CHARS], len(row.sent),
                 hashlib.sha256(row.sent.encode("utf-8", "surrogatepass")).hexdigest(), because.kind or None, because.ref, because.session, because.turn,
                 tenancy.current() == tenancy.TRIAL, rules.of(row.kind)))

    def after(self, row: Row) -> None:
        ms = min(int((time.monotonic() - row.began) * 1000), 2**31 - 1)
        task = asyncio.get_running_loop().create_task(self._after(row, ms), name="egress-after", context=contextvars.copy_context())
        self._writing.add(task)
        task.add_done_callback(self._writing.discard)

    async def _after(self, row: Row, ms: int) -> None:
        try:
            await self._do("UPDATE egress_log SET outcome = %s, status_code = %s, error_code = %s, duration_ms = %s, ended_at = clock_timestamp() WHERE id = %s",
                           (row.outcome, row.status, (row.error or "")[:80] or None, ms, row.id))
        except Exception as exc:  # noqa: BLE001 - what went out is on record; only how it ended is not
            log.warning("egress: how a call ended was not written kind=%s error=%s", row.kind, type(exc).__name__)

    async def settle(self) -> None:
        """Wait for what is still being written (shutdown and tests)."""
        while waiting := [t for t in self._writing if not t.done()]:
            await asyncio.wait(waiting, timeout=WRITE_S)
            if all(not t.done() for t in waiting):
                return


async def sweep(conn, *, days: int) -> int:
    return (await conn.execute("DELETE FROM egress_log WHERE at < now() - make_interval(days => %s)", (days,))).rowcount
