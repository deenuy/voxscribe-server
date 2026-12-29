"""What Vox noticed and asks about: proposals, the person's switch for them, and what they said no to (migration 045).

A proposal is a quarantined item with the source `session`. Every way that memory is read asks for active items, so no
answer, no voice and no agent is given one. The person's yes is `confirm`, their own wording is `correct`, their no is
`delete`: the ways every item has (store.py), which also keep the digest of a no.

app/local/projects/noticing.py reads the conversations and makes the proposals.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime

from app.local.memory_store import records as r
from app.local.memory_store.store import MemoryStore, _rows

log = logging.getLogger("app.local.memory.noticed")

AT_MOST_A_DAY = 3


class Noticed(MemoryStore):
    async def learning(self) -> datetime | None:
        """Since when questions may be read; None while it is off, which it is until the person turns it on."""
        async with self._pool.connection() as conn:
            rows = await _rows(conn, "SELECT learns_since FROM memory_settings WHERE learns")
        return rows[0][0] if rows else None

    async def set_learning(self, on: bool) -> datetime | None:
        """Turned on again it begins anew: what was asked in between is never read. On when it is on changes nothing."""
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO memory_settings AS s (learns, learns_since) VALUES (%(on)s, CASE WHEN %(on)s THEN %(now)s::timestamptz END)"
                " ON CONFLICT (only_row) DO UPDATE SET learns = excluded.learns,"
                " learns_since = CASE WHEN s.learns AND excluded.learns THEN s.learns_since ELSE excluded.learns_since END",
                {"on": on, "now": self._clock()})
        return await self.learning()

    async def made_since(self, start: datetime) -> int:
        """Proposals made since then, also those that were answered."""
        async with self._pool.connection() as conn:
            ((count,),) = await _rows(conn, "SELECT count(*) FROM memory_items WHERE scope = 'person' AND source_kind = %s AND created_at >= %s", (r.SOURCE_SESSION, start))
        return count

    async def propose(self, runs: Sequence[str], items: Sequence[r.NewItem]) -> int:
        """Marks these questions read and keeps the proposals, together, so that a stop in between repeats nothing. Nothing is
        kept when the person turned it off meanwhile, or deleted the conversation. Left out is what is known, waits already,
        or was refused before. Returns how many were kept."""
        now, made = self._clock(), []
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            since = await _rows(conn, "SELECT learns_since FROM memory_settings WHERE learns FOR SHARE")
            if not since:
                return 0
            read = await _rows(conn, "UPDATE ask_runs SET learned_at = %s WHERE id = ANY(%s::uuid[]) AND project_id IS NULL AND learned_at IS NULL"
                                     " AND created_at >= %s RETURNING id", (now, list(runs), since[0][0]))
            if not read or not items:
                return 0
            known = await self._select(conn, "deleted_at IS NULL AND scope IN ('person', 'tenant') AND state <> 'superseded'", {"limit": 2000})
            refused = {d for (d,) in await _rows(conn, "SELECT digest FROM memory_declined WHERE digest = ANY(%s)", ([r.digest_of(i.content) for i in items],))}
            for new in items:
                if r.digest_of(new.content) in refused or any(r.same_words(i.content, new.content) for i in known):
                    continue
                item, _, stored = await self._keep(conn, new, True, now)        # held back like what the scan flags: it needs their word
                if stored:
                    known.append(item)
                    made.append(item.id)
        for item_id in made:
            self._changed(item_id)
        return len(made)

    async def let_go(self, thread: str) -> None:
        """The conversation is deleted, and with it what was proposed from it and has no answer yet. That is no no."""
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            gone = await self._empty(conn, f"{r.PROPOSED} AND source_ref = %(thread)s", {"thread": thread}, self._clock())
        for item_id in gone:
            self._changed(item_id)
