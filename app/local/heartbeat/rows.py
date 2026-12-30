"""The heartbeat's own connection. The pool lends connections for a person's data, inside that person's scope (app/local/tenancy.py). What is
written here is the platform's and about nobody, so it does not go through it: one connection, on the engine's own schema and never on a
person's, one piece of work at a time. A conversation that needs many connections does not keep the heartbeat waiting, and the other way round.

A connection that broke is let go, and the next piece of work opens a new one.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

import psycopg
from psycopg import sql


class Rows:
    def __init__(self, app) -> None:
        self._app = app
        self._conn: psycopg.AsyncConnection | None = None
        self._one = asyncio.Lock()

    async def _open(self) -> psycopg.AsyncConnection:
        if self._conn is None or self._conn.closed:
            pool = self._app.state.store.pool
            self._conn = await psycopg.AsyncConnection.connect(pool.database_url, autocommit=True, connect_timeout=5)
            if pool.base_schema:
                await self._conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(pool.base_schema)))
        return self._conn

    async def do(self, work: Callable[[psycopg.AsyncConnection], Awaitable[object]]) -> object:
        """`work` in one transaction."""
        async with self._one:
            try:
                conn = await self._open()
                async with conn.transaction():
                    return await work(conn)
            except BaseException:
                await self._let_go()
                raise

    async def all(self, statement: str, params: Sequence = ()) -> list[tuple]:
        async def work(conn) -> list[tuple]:
            cur = await conn.execute(statement, params)
            return await cur.fetchall() if cur.description else []
        return await self.do(work)

    async def _let_go(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                await conn.close()
            except Exception:  # noqa: BLE001 - closing a broken connection may itself fail
                pass

    async def close(self) -> None:
        async with self._one:
            await self._let_go()


def rows_of(app) -> Rows:
    held = getattr(app.state, "heartbeat_rows", None)
    if held is None:
        held = app.state.heartbeat_rows = Rows(app)
    return held
