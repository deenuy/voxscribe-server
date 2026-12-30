"""The board's own rows (migration 080), in the tenant's scope. No word of theirs goes to a log or an event.

There is one way to change a state: `move`. It locks the row, asks states.check, and writes the change with its event in one transaction,
so a change that is refused leaves nothing behind and one that is made always says when and from what.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta

from psycopg.rows import dict_row

from app.local import tenancy
from app.local.staff import states as st
from app.local.staff.states import Assignment, Event, NotAllowed

log = logging.getLogger("app.local.staff.store")

LEASE = timedelta(minutes=5)            # a run that says nothing for so long is taken for dead
MOST_TRIES = 3
KEPT = timedelta(days=90)               # after its end
ACCEPTED, SETTLED, OVER, BY_PERSON, LONGER, LAPSED = "accepted", "settled", "its_time_is_over", "by_person", "extended", "said_nothing"

_ROW = ("source_kind, source_id, type, title, state, owner_id, goal, state_reason, step, wake_at, wake_on, expires_at, done_when, created_by,"
        " created_at, updated_at, closed_at, parent_id")


class Rows:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Rows:
        return cls(app.state.store.pool)

    async def _all(self, sql: str, params=()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else []
            await conn.commit()
        return rows

    # ── reading ──────────────────────────────────────────────────────────────

    async def get(self, id_: str) -> Assignment | None:
        rows = await self._all(f"SELECT {_ROW} FROM assignments WHERE id = %s", (id_,))
        return Assignment(**rows[0]) if rows else None

    async def lately(self, since: datetime, kind: str | None = None) -> dict[str, Assignment]:
        """Those that are open and those that closed after `since`, by id."""
        rows = await self._all(f"SELECT {_ROW} FROM assignments WHERE (closed_at IS NULL OR closed_at > %s) AND (%s::text IS NULL OR source_kind = %s)", (since, kind, kind))
        return {a.id: a for a in (Assignment(**r) for r in rows)}

    async def events(self, id_: str) -> list[Event]:
        """The newest first."""
        return [Event(r["at"], r["to_state"], r["from_state"] or "", r["note"]) for r in
                await self._all("SELECT at, from_state, to_state, note FROM assignment_events WHERE assignment_id = %s ORDER BY at DESC, id DESC LIMIT 100", (id_,))]

    # ── the one way to change a state ────────────────────────────────────────

    async def adopt(self, a: Assignment, now: datetime, note: str = ACCEPTED) -> bool:
        """A row for this work, as it is now. False: it has one that is open, and that one is left as it is. A closed one is opened again,
        because its source says that the work goes on."""
        async with self._pool.connection() as conn, conn.transaction():
            made = await conn.execute(
                "INSERT INTO assignments AS x (id, tenant, owner_id, parent_id, type, title, goal, state, state_reason, step, progress, wake_at, wake_on, expires_at, done_when,"
                " source_kind, source_id, created_by, created_at, updated_at, closed_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (source_kind, source_id) DO UPDATE SET state = EXCLUDED.state, title = EXCLUDED.title, expires_at = EXCLUDED.expires_at, closed_at = EXCLUDED.closed_at,"
                " updated_at = EXCLUDED.updated_at WHERE x.closed_at IS NOT NULL AND EXCLUDED.closed_at IS NULL RETURNING id",
                (a.id, tenancy.current_tenant(), a.owner_id, a.parent_id, a.type, a.title, a.goal, a.state, a.state_reason, a.step, a.step / a.steps if a.step and a.steps else None,
                 a.wake_at, a.wake_on, a.expires_at, a.done_when, a.source_kind, a.source_id, a.created_by, a.created_at or now, now, a.closed_at))
            if await made.fetchone() is None:
                return False
            await self._event(conn, a.id, None, a.state, note, now)
        return True

    async def move(self, id_: str, to: str, now: datetime, note: str = "", *, reason: str = "") -> bool:
        """Change its state, with the event that says so. False: there is no such row, or it is so already. Raises NotAllowed.
        What closes takes its open run with it: whoever works on that is told at its next beat."""
        async with self._pool.connection() as conn, conn.transaction():
            row = await (await conn.execute("SELECT type, state FROM assignments WHERE id = %s FOR UPDATE", (id_,))).fetchone()
            if row is None or not st.check(row[0], row[1], to):
                return False
            closed = to in st.CLOSED
            await conn.execute("UPDATE assignments SET state = %s, state_reason = %s, updated_at = %s, closed_at = %s WHERE id = %s", (to, reason, now, now if closed else None, id_))
            await self._event(conn, id_, row[1], to, note, now)
            if closed:
                await conn.execute("UPDATE assignment_runs SET state = 'cancelled', ended_at = %s WHERE assignment_id = %s AND ended_at IS NULL", (now, id_))
        log.info("staff: moved kind=%s from=%s to=%s note=%s", id_.split(":")[0], row[1], to, note or "none")
        return True

    @staticmethod
    async def _event(conn, id_: str, before: str | None, to: str, note: str, now: datetime) -> None:
        await conn.execute("INSERT INTO assignment_events (tenant, assignment_id, at, from_state, to_state, note) VALUES (%s, %s, %s, %s, %s, %s)",
                           (tenancy.current_tenant(), id_, now, before, to, note))

    async def close(self, a: Assignment, to: str, now: datetime, note: str) -> bool:
        """Work of a source is over for a reason that the source has no row for: its end came, or its own row is gone with it."""
        await self.adopt(a, now)
        return await self.move(a.id, to, now, note)

    async def lengthen(self, a: Assignment, until: datetime, now: datetime) -> None:
        """Another end, for work whose own table has no place for one."""
        await self.adopt(a.but(expires_at=until), now)
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE assignments SET expires_at = %s, updated_at = %s WHERE id = %s", (until, now, a.id))
            await self._event(conn, a.id, a.state, a.state, LONGER, now)

    async def forget(self, id_: str) -> None:
        """Its source knows it no longer: the person deleted it."""
        await self._all("DELETE FROM assignments WHERE id = %s", (id_,))

    async def tidy(self, now: datetime) -> None:
        await self._all("DELETE FROM assignments WHERE closed_at < %s", (now - KEPT,))

    # ── runs, for work that keeps them here ──────────────────────────────────

    async def begin_run(self, id_: str, now: datetime) -> str | None:
        """The run that was begun, or the one that waits to be tried again. None: somebody works on it. Its assignment has a row (adopt)."""
        rows = await self._all(
            "INSERT INTO assignment_runs AS r (id, tenant, assignment_id, state, started_at, heartbeat_at) VALUES (%s, %s, %s, 'working', %s, %s)"
            " ON CONFLICT (assignment_id) WHERE ended_at IS NULL DO UPDATE SET state = 'working', heartbeat_at = EXCLUDED.heartbeat_at WHERE r.state = 'retrying' RETURNING id::text",
            (str(uuid.uuid4()), tenancy.current_tenant(), id_, now, now))
        if rows:
            await self.move(id_, st.WORKING, now)
        return rows[0]["id"] if rows else None

    async def beat(self, run: str, now: datetime) -> bool:
        """Whoever works says so, well within LEASE. False: it was cancelled, ended or given to somebody else, and the work stops."""
        return bool(await self._all("UPDATE assignment_runs SET heartbeat_at = %s WHERE id = %s AND state = 'working' RETURNING 1 AS mine", (now, run)))

    async def end_run(self, run: str, now: datetime, *, outcome: str = "ok", error: str = "") -> bool:
        """Once. A run that failed does not close its assignment: whoever owns it says what comes next with `move`."""
        return bool(await self._all("UPDATE assignment_runs SET state = %s, ended_at = %s, outcome = %s, error = %s WHERE id = %s AND ended_at IS NULL RETURNING 1 AS mine",
                                    ("failed" if error else "completed", now, outcome, error, run)))

    async def lapse(self, now: datetime) -> int:
        """A run whose lease ran out is to be tried again, and after MOST_TRIES it has failed. Work with an end fails with it; what comes back goes on."""
        dead = await self._all(
            "UPDATE assignment_runs SET state = CASE WHEN attempt >= %(most)s THEN 'failed' ELSE 'retrying' END, attempt = CASE WHEN attempt >= %(most)s THEN attempt ELSE attempt + 1 END,"
            " ended_at = CASE WHEN attempt >= %(most)s THEN %(now)s::timestamptz END, error = 'lease_ran_out' WHERE state = 'working' AND heartbeat_at < %(before)s RETURNING assignment_id, state",
            {"most": MOST_TRIES, "now": now, "before": now - LEASE})
        for r in dead:
            a = await self.get(r["assignment_id"])
            to = st.RETRYING if r["state"] == st.RETRYING else st.FAILED if a.type in (st.MISSION, st.ONE_OFF) else st.WATCHING if a.type in (st.WATCH, st.STANDING) else st.SLEEPING
            try:
                await self.move(a.id, to, now, LAPSED)
            except NotAllowed as exc:           # it was closed or paused meanwhile
                log.info("staff: a run that ended changed nothing code=%s", exc.code)
        return len(dead)
