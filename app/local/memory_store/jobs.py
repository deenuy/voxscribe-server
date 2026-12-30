"""Work that memory owes after a turn or a conversation, kept in a table so that a restart loses none of it (migration 061,
VOX-AGT-024 items 9 and 14).

    put(app, kind, payload, key=..., after_s=...)   one row and nothing more: no turn waits for the work itself
    handler(kind, work)                             what does a kind of work. Whoever owns the work says so as the engine starts
    Worker                                          one loop. It takes what is due while nobody speaks, and gives way to a reply

A piece of work with a key is one row however often it is asked for. Done, its row is gone. Failed, it waits and is tried again,
MOST_TRIES times; then it stays as failed, where it is counted. What a row holds is identifiers: never a remembered word.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable

from app.local import tenancy
from app.local.voice import replying

log = logging.getLogger("app.local.memory")

KINDS = ("extract", "summarize", "rebuild_profile", "purge")
POLL_S = 20.0
QUIET_S = 20.0                  # nobody said anything for this long
AT_ONCE = 5
MOST_TRIES = 5
AGAIN_S = 120                   # times the number of tries so far

_HANDLERS: dict[str, Callable[[object, dict], Awaitable[object]]] = {}


def handler(kind: str, work: Callable[[object, dict], Awaitable[object]]) -> None:
    _HANDLERS[kind] = work


async def put(app, kind: str, payload: dict | None = None, *, key: str | None = None, after_s: float = 0.0) -> bool:
    """Never raises: work that could not be written down is told in the log, and the turn goes on."""
    try:
        async with app.state.store.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO memory_jobs (type, payload, dedupe_key, run_after) VALUES (%s, %s::jsonb, %s, now() + make_interval(secs => %s))"
                " ON CONFLICT (dedupe_key) DO NOTHING", (kind, json.dumps(payload or {}), key, after_s))
        return True
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("memory: work was not written down kind=%s error=%s", kind, type(exc).__name__)
        return False


async def waiting(app) -> dict[str, int]:
    """How much is waiting and how much failed, for the screen. No words."""
    async with app.state.store.pool.connection() as conn:
        rows = await (await conn.execute("SELECT status, count(*) FROM memory_jobs GROUP BY 1")).fetchall()
    return {status: count for status, count in rows}


class Worker:
    def __init__(self, app) -> None:
        self._app = app
        self._loop: asyncio.Task | None = None
        self._recovered: set[str | None] = set()

    def start(self) -> None:
        self._loop = asyncio.get_running_loop().create_task(self._run(), name="memory-jobs")

    async def stop(self) -> None:
        if self._loop is not None:
            self._loop.cancel()
            await asyncio.gather(self._loop, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(POLL_S)
            try:
                await self.round()
            except Exception as exc:  # noqa: BLE001 - the next round tries again
                log.warning("memory: a round of work failed error=%s", type(exc).__name__)

    async def round(self) -> int:
        """What is due, for each person. How many pieces were done."""
        if not await replying.quiet(self._app, for_s=QUIET_S, at_most_s=1):
            return 0
        pool, done = self._app.state.store.pool, 0
        for tenant in await pool.provisioner.known_tenants() if pool.enforced else [None]:
            with tenancy.tenant_scope(tenant) if tenant is not None else contextlib.nullcontext():
                done += await self._tenant(tenant)
        return done

    async def _tenant(self, tenant: str | None) -> int:
        pool, done = self._app.state.store.pool, 0
        async with pool.connection() as conn, conn.transaction():
            if tenant not in self._recovered:           # what was being done when the engine stopped is done again
                await conn.execute("UPDATE memory_jobs SET status = 'waiting' WHERE status = 'running'")
                self._recovered.add(tenant)
            due = await (await conn.execute(
                "UPDATE memory_jobs SET status = 'running', attempts = attempts + 1 WHERE id IN (SELECT id FROM memory_jobs"
                " WHERE status = 'waiting' AND run_after <= now() ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED) RETURNING id, type, payload, attempts",
                (AT_ONCE,))).fetchall()
        for job, kind, payload, tries in sorted(due):
            work, failed = _HANDLERS.get(kind), None
            if replying.reply_in_progress(self._app):           # somebody speaks: it waits for the next round, and that was no try
                sql, args = "UPDATE memory_jobs SET status = 'waiting', attempts = attempts - 1 WHERE id = %s", (job,)
            else:
                try:
                    if work is None:
                        raise LookupError(kind)
                    await work(self._app, payload or {})
                    done += 1
                except Exception as exc:  # noqa: BLE001 - one piece of work is not the next one's trouble
                    failed = type(exc).__name__
                if failed is None:
                    sql, args = "DELETE FROM memory_jobs WHERE id = %s", (job,)
                elif tries >= MOST_TRIES:
                    sql, args = "UPDATE memory_jobs SET status = 'failed', dedupe_key = NULL WHERE id = %s", (job,)
                else:
                    sql, args = "UPDATE memory_jobs SET status = 'waiting', run_after = now() + make_interval(secs => %s) WHERE id = %s", (AGAIN_S * tries, job)
                if failed is not None:
                    log.warning("memory: work failed kind=%s tries=%d error=%s", kind, tries, failed)
            async with pool.connection() as conn, conn.transaction():
                await conn.execute(sql, args)
        return done
