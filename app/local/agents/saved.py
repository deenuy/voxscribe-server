"""Where a run's working state is kept: run_states, in the tenant's own schema (VOX-AGT-009).

Why not the orchestration library's own Postgres checkpointer (langgraph-checkpoint-postgres 3.3.0):
it creates and migrates tables of its own, outside this engine's migrations and with no tenant and no
age on them, so erase, export and the seven-day limit would each need a special case; and it decodes
into Python objects chosen by names in the stored bytes, held back by an allowlist, which is the part
its advisories were about (CVE-2025-64439, CVE-2026-27794, CVE-2026-28277, CVE-2026-48775). A run's
state here is one small record that is read as data and nothing else.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from app.local import tenancy
from app.local.agents.state import MAX_CHARS, RunState, StateUnreadable, decode, encode

KEEP = timedelta(days=7)


async def write(conn, run_id: str, state: RunState, now: datetime) -> None:
    """In the caller's own transaction."""
    text = encode(state)
    if len(text) > MAX_CHARS:
        raise StateUnreadable("too large")
    await conn.execute(
        "INSERT INTO run_states (run_id, tenant, state, saved_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (run_id) DO UPDATE SET state = EXCLUDED.state, saved_at = EXCLUDED.saved_at",
        (run_id, tenancy.current_tenant(), text, now))


class SavedStates:
    def __init__(self, pool, clock: Callable[[], datetime]) -> None:
        self._pool, self._clock = pool, clock

    async def save(self, run_id: str, state: RunState) -> None:
        async with self._pool.connection() as conn:
            await write(conn, run_id, state, self._clock())
            await conn.commit()

    async def load(self, run_id: str) -> RunState | None:
        """None when the run has none. Raises StateUnreadable for one that is not the engine's."""
        async with self._pool.connection() as conn:
            row = await (await conn.execute(
                "SELECT state FROM run_states WHERE run_id = %s", (run_id,))).fetchone()
        return decode(row[0]) if row else None

    async def purge(self) -> int:
        """Remove the state of every run that ended seven days ago or earlier."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "DELETE FROM run_states s USING agent_runs r WHERE r.id = s.run_id AND r.finished_at <= %s",
                (self._clock() - KEEP,))
            await conn.commit()
        return cur.rowcount
