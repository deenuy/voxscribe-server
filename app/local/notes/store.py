"""The rows of conversation_notes (migration 055), in the tenant's scope. No word of one goes to a log, an event or a trace.

A note lives as long as its conversation, and 90 days at most. That is held here, and not where a conversation is deleted: whatever way it went, its note is gone with it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from psycopg.rows import dict_row

from app.local.epoch import Outdated

KEPT_DAYS, LATELY_DAYS, LATELY_MOST, LATELY_CHARS = 90, 14, 3, 600
NOTE_CHARS = 400
_THERE = ("(kind = 'ask' AND EXISTS (SELECT 1 FROM ask_runs r WHERE r.thread_id::text = conversation_notes.ref)"
          " OR kind = 'voice' AND EXISTS (SELECT 1 FROM turns t WHERE t.meeting_id = conversation_notes.ref))")


@dataclass(frozen=True)
class Note:
    kind: str
    ref: str
    at: datetime
    note: str
    edited: bool = False


class Notes:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Notes:
        return cls(app.state.store.pool)

    async def _all(self, sql: str, params=()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else []
            await conn.commit()
        return rows

    async def _if_still(self, only_if: int | None, sql: str, params: dict) -> list[dict]:
        async with self._pool.connection() as conn, conn.transaction():
            conn.row_factory = dict_row
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || '.memory', 0))")     # the one that a forgetting holds
            row = await (await conn.execute("SELECT epoch FROM memory_state")).fetchone()
            if only_if is not None and (row["epoch"] if row else 0) != only_if:
                raise Outdated
            return await (await conn.execute(sql, params)).fetchall()

    async def since(self) -> datetime | None:
        rows = await self._all("SELECT notes_since FROM memory_settings")
        return rows[0]["notes_since"] if rows else None

    async def turn(self, on: bool) -> datetime | None:
        """Turned on again it begins anew: what was said in between is never read. On when it is on changes nothing."""
        now = datetime.now(UTC) if on else None
        await self._all("INSERT INTO memory_settings AS s (notes_since) VALUES (%(now)s) ON CONFLICT (only_row) DO UPDATE"
                        " SET notes_since = CASE WHEN %(on)s THEN coalesce(s.notes_since, excluded.notes_since) END", {"now": now, "on": on})
        return await self.since()

    async def tidy(self) -> None:
        """Without the notes whose conversation is gone, and without old ones."""
        await self._all(f"DELETE FROM conversation_notes WHERE NOT {_THERE} OR at < now() - make_interval(days => %s)", (KEPT_DAYS,))

    async def all(self) -> list[Note]:
        await self.tidy()
        return [Note(**r) for r in await self._all("SELECT kind, ref, at, note, edited FROM conversation_notes WHERE note IS NOT NULL ORDER BY at DESC LIMIT 500")]

    async def lately(self, *, but: str = "") -> list[Note]:
        """The last few, for a step that writes to the person. `but`: the conversation that is going on."""
        rows = await self._all(f"SELECT kind, ref, at, note, edited FROM conversation_notes WHERE note IS NOT NULL AND ref <> %s AND at > now() - make_interval(days => %s) AND {_THERE}"
                               " ORDER BY at DESC LIMIT %s", (but, LATELY_DAYS, LATELY_MOST))
        return [Note(**r) for r in rows]

    async def epoch(self) -> int:
        """How often something was forgotten (memory_store/forgetting.py). It takes the notes that were made from it, and they are made again."""
        rows = await self._all("SELECT epoch FROM memory_state")
        return rows[0]["epoch"] if rows else 0

    async def keep(self, kind: str, ref: str, at: datetime, note: str | None, only_if: int | None = None) -> bool:
        """Raises Outdated when something was forgotten since `only_if` was read: the note may hold it.
        Not when the person turned it off meanwhile, deleted the note or the conversation, or wrote it themselves."""
        rows = await self._if_still(only_if, "INSERT INTO conversation_notes AS n (kind, ref, at, note) SELECT %(kind)s, %(ref)s, %(at)s, %(note)s FROM memory_settings WHERE notes_since IS NOT NULL"
                               " ON CONFLICT (kind, ref) DO UPDATE SET at = excluded.at, note = CASE WHEN n.edited THEN n.note ELSE coalesce(excluded.note, n.note) END, made_at = now()"
                               " WHERE NOT n.gone RETURNING note", {"kind": kind, "ref": ref, "at": at, "note": note})
        await self.tidy()
        return bool(rows and rows[0]["note"])

    async def change(self, kind: str, ref: str, note: str) -> bool:
        return bool(await self._all("UPDATE conversation_notes SET note = %s, edited = true WHERE kind = %s AND ref = %s AND note IS NOT NULL RETURNING ref", (note, kind, ref)))

    async def remove(self, kind: str, ref: str) -> None:
        await self._all("UPDATE conversation_notes SET note = NULL, gone = true WHERE kind = %s AND ref = %s", (kind, ref))

    async def remove_all(self) -> None:
        await self._all("UPDATE conversation_notes SET note = NULL, gone = true")
