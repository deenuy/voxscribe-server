"""The rows of routines (migrations 048, 071, 074 and the owners of 083), in the tenant's scope. No word of theirs goes to a log or an event."""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.ask import scout
from app.local.context import zone

ACTIVE, PAUSED = "active", "paused"
NEW, NOTHING_NEW, FAILED, NETWORK_OFF = "new", "nothing_new", "failed", "network_off"
MOST = 3                        # active at a time (VOX-AGT-012 item 5)
HISTORY = 30
WEB, RESEARCH = "web", "research"       # the kind: one answer of Ask, or research.py


@dataclass(frozen=True)
class Routine:
    id: str
    title: str
    task: str
    searches: tuple[str, ...]
    about: str
    days: tuple[int, ...]
    at_minute: int
    zone: str
    thread_id: str
    state: str
    next_number: int
    next_at: datetime | None
    created_at: datetime
    kind: str = WEB
    sources: tuple[str, ...] = ()
    template: str = ""
    max_items: int = 5
    dedupe: bool = True
    quiet_if_empty: bool = True
    delivery: dict = field(default_factory=dict)
    budget: dict = field(default_factory=dict)
    agent_id: str | None = None         # the agent of the chat that it was begun in, and that it tells in; none: Vox itself
    owner: str | None = None            # the name of the agent that looks after it and does its work (migration 083); none: Vox does

    def after(self, moment: datetime) -> datetime:
        """The next time after `moment`, on the clock of its zone. A time that the clock change skips comes an hour later."""
        tz = zone(self.zone)
        day = moment.astimezone(tz).date()
        for ahead in range(9):
            on = day + timedelta(days=ahead)
            at = datetime(on.year, on.month, on.day, self.at_minute // 60, self.at_minute % 60, tzinfo=tz)
            if on.isoweekday() in self.days and at > moment:
                return at
        raise ValueError("a routine without a day")


def _columns(thread: str, agent: str, owner: str) -> str:
    return (f"id::text, title, task, searches, about, days, at_minute, zone, {thread}::text AS thread_id, state, next_number, next_at, created_at,"
            f" kind, sources, template, max_items, dedupe, quiet_if_empty, delivery, budget, {agent} AS agent_id, {owner} AS owner")


# With an agent that looks after routines (ask/scout/): its conversation, its face and its name. The routine's own row stays as it was, so that
# without the agent, or with its switch off, everything is as it was.
_BEGUN_WITH = "(SELECT x.agent_id::text FROM ask_runs x WHERE x.id = routines.thread_id)"
_OWNER = "(SELECT {} FROM routine_owners o JOIN personal_agents a ON a.preset = o.agent WHERE o.routine_id = {}.id)"
_OF_OWNER = {what: _OWNER.format(what, "routines") for what in ("o.thread_id", "a.id::text", "a.name")}
_COLUMNS = _columns("thread_id", _BEGUN_WITH, "NULL")
_OWNED = _columns(f"coalesce({_OF_OWNER['o.thread_id']}, thread_id)", f"coalesce({_OF_OWNER['a.id::text']}, {_BEGUN_WITH})", _OF_OWNER["a.name"])
_RUN = ("id::text, number, due_at, started_at, ended_at, outcome, found, shown, ask_run_id::text, attempts, error, summary, counts, seen_at, manual,"
        " failure_told, prompt_asked_at, prompt_tries, prompted_at, looked_at, announce")


def _routine(r: dict) -> Routine:
    return Routine(**{**r, "searches": tuple(r["searches"]), "days": tuple(r["days"]), "sources": tuple(r["sources"])})


class Store:
    def __init__(self, pool, *, owners: bool = False) -> None:
        self._pool, self._owners, self._columns = pool, owners, _OWNED if owners else _COLUMNS

    @classmethod
    def for_app(cls, app) -> Store:
        return cls(app.state.store.pool, owners=scout.on(app))

    async def _all(self, sql: str, params: Sequence | dict = ()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else []
            await conn.commit()
        return rows

    async def add(self, r: Routine, now: datetime) -> bool:
        """False: there is one with this name."""
        try:
            await self._all(
                "INSERT INTO routines (id, tenant, title, task, searches, about, days, at_minute, zone, thread_id, state, next_number, next_at, created_at, changed_at,"
                " kind, sources, template, max_items, dedupe, quiet_if_empty, delivery, budget)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (r.id, tenancy.current_tenant(), r.title, r.task, list(r.searches), r.about, list(r.days), r.at_minute, r.zone, r.thread_id, r.state,
                 r.next_number, r.next_at, now, now, r.kind, list(r.sources), r.template, r.max_items, r.dedupe, r.quiet_if_empty, Jsonb(r.delivery), Jsonb(r.budget)))
        except UniqueViolation:
            return False
        return True

    async def get(self, routine: str) -> Routine | None:
        rows = await self._all(f"SELECT {self._columns} FROM routines WHERE id = %s", (routine,))
        return _routine(rows[0]) if rows else None

    async def all(self) -> list[Routine]:
        return [_routine(r) for r in await self._all(f"SELECT {self._columns} FROM routines ORDER BY state, created_at DESC")]

    async def named(self, title: str) -> Routine | None:
        rows = await self._all(f"SELECT {self._columns} FROM routines WHERE lower(title) = lower(%s)", (title,))
        return _routine(rows[0]) if rows else None

    async def in_thread(self, thread: str) -> bool:
        return bool(await self._all("SELECT 1 FROM routines WHERE thread_id = %s LIMIT 1", (thread,))
                    or self._owners and await self._all("SELECT 1 FROM routine_owners WHERE thread_id = %s LIMIT 1", (thread,)))

    async def active(self) -> int:
        return (await self._all("SELECT count(*) AS n FROM routines WHERE state = 'active'"))[0]["n"]

    async def set(self, routine: str, now: datetime, **values) -> Routine | None:
        """`values` are columns, named by this program and never by a caller."""
        if self._owners and "thread_id" in values and await self._all("UPDATE routine_owners SET thread_id = %s WHERE routine_id = %s RETURNING 1 AS done", (values["thread_id"], routine)):
            del values["thread_id"]             # it is told in its agent's conversation, and the one from before stays its own
        values = {k: list(v) if isinstance(v, tuple) else Jsonb(v) if isinstance(v, dict) else v for k, v in values.items()}
        names = ", ".join([*(f"{k} = %({k})s" for k in values), "changed_at = %(now)s"])
        rows = await self._all(f"UPDATE routines SET {names} WHERE id = %(id)s RETURNING {self._columns}", {**values, "now": now, "id": routine})
        return _routine(rows[0]) if rows else None

    async def remove(self, routine: str) -> bool:
        return bool(await self._all("DELETE FROM routines WHERE id = %s RETURNING 1 AS gone", (routine,)))

    # ── each time ────────────────────────────────────────────────────────────

    async def begin(self, routine: str, number: int, due: datetime, now: datetime) -> bool:
        """False: this time was done before. One that was cut off is done again: it only reads."""
        return bool(await self._all(
            "INSERT INTO routine_runs (id, tenant, routine_id, number, due_at, started_at) VALUES (%s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (routine_id, number) DO UPDATE SET started_at = EXCLUDED.started_at WHERE routine_runs.ended_at IS NULL RETURNING 1 AS mine",
            (str(uuid.uuid4()), tenancy.current_tenant(), routine, number, due, now)))

    async def end(self, routine: str, number: int, now: datetime, outcome: str, *, found: int = 0, shown: int = 0, run: str | None = None) -> None:
        await self._all("UPDATE routine_runs SET ended_at = %s, outcome = %s, found = %s, shown = %s, ask_run_id = %s WHERE routine_id = %s AND number = %s",
                        (now, outcome, found, shown, run, routine, number))

    async def history(self, routine: str) -> list[dict]:
        return await self._all(f"SELECT {_RUN} FROM routine_runs WHERE routine_id = %s ORDER BY number DESC LIMIT %s", (routine, HISTORY))

    # ── a time of the kind research (migration 071) ──────────────────────────

    async def try_once(self, routine: str, number: int, due: datetime, now: datetime, *, manual: bool = False, announce: bool = False) -> tuple[str, int] | None:
        """(the row of this time, how often it was begun with this one). None: it has ended. Begun again, it keeps the hour it was first begun at."""
        rows = await self._all(
            "INSERT INTO routine_runs (id, tenant, routine_id, number, due_at, started_at, attempts, manual, announce) VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s)"
            " ON CONFLICT (routine_id, number) DO UPDATE SET attempts = routine_runs.attempts + 1"
            " WHERE routine_runs.ended_at IS NULL RETURNING id::text, attempts", (str(uuid.uuid4()), tenancy.current_tenant(), routine, number, due, now, manual, announce))
        return (rows[0]["id"], rows[0]["attempts"]) if rows else None

    async def note(self, routine: str, number: int, **values) -> None:
        """`values` are columns of a time, named by this program: error, summary, counts, seen_at, failure_told and those of the spoken question."""
        values = {k: Jsonb(v) if isinstance(v, dict) else v for k, v in values.items()}
        names = ", ".join(f"{k} = %({k})s" for k in values)
        await self._all(f"UPDATE routine_runs SET {names} WHERE routine_id = %(routine)s AND number = %(number)s", {**values, "routine": routine, "number": number})

    async def run(self, routine: str, number: int) -> dict | None:
        rows = await self._all(f"SELECT {_RUN} FROM routine_runs WHERE routine_id = %s AND number = %s", (routine, number))
        return rows[0] if rows else None

    async def see(self, routine: str, number: int | None, now: datetime) -> list[int]:
        """The person opened it: this time, or with None every one that had something. The numbers that were unread until now."""
        rows = await self._all("UPDATE routine_runs SET seen_at = %s WHERE routine_id = %s AND seen_at IS NULL AND ended_at IS NOT NULL"
                               " AND (%s::int IS NULL OR number = %s) RETURNING number", (now, routine, number, number))
        return [r["number"] for r in rows]

    async def keep(self, run: str, items: Sequence[dict], summary: str | None, counts: dict, now: datetime) -> bool:
        """What one time found, in its order ({key, title, url, fields}), with the result as it was written: all of it or nothing, and once.
        False: it was kept before, and this is left as it was. From here on the time is only told (`looked_at`)."""
        async with self._pool.connection() as conn:
            took = await conn.execute("UPDATE routine_runs SET looked_at = %s, summary = %s, counts = %s, error = NULL WHERE id = %s AND looked_at IS NULL RETURNING routine_id",
                                      (now, summary, Jsonb(counts), run))
            row = await took.fetchone()
            for position, x in enumerate(items if row else ()):
                await conn.execute("INSERT INTO routine_items (id, tenant, run_id, routine_id, position, dedupe_key, title, url, fields, verified_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                                   " ON CONFLICT (run_id, dedupe_key) DO NOTHING",
                                   (str(uuid.uuid4()), tenancy.current_tenant(), run, row[0], position, x["key"], x["title"], x["url"], Jsonb(x["fields"]), now))
            await conn.commit()
        return row is not None

    async def kept(self, run: str) -> list[dict]:
        """The finds of one time as they were kept, in their order: {key, title, url, fields, saved, skipped}."""
        return await self._all("SELECT dedupe_key AS key, title, url, fields, saved_at IS NOT NULL AS saved, skipped_at IS NOT NULL AS skipped FROM routine_items WHERE run_id = %s ORDER BY position", (run,))

    async def mark(self, run: str, key: str, what: str, now: datetime) -> bool:
        """The person said of a find "save it" (`save`) or "skip that" (`skip`), or takes it back (`clear`). The one undoes the other. False: no such find."""
        saved, skipped = (now if what == "save" else None), (now if what == "skip" else None)
        return bool(await self._all("UPDATE routine_items SET saved_at = %s, skipped_at = %s WHERE run_id = %s AND dedupe_key = %s RETURNING 1 AS done", (saved, skipped, run, key)))

    async def unended(self) -> list[dict]:
        """Times of research without an end, the newest of each routine first, with what the routine says now and whether a later time of it has ended."""
        return await self._all(
            "SELECT x.id::text AS run, x.routine_id::text AS routine, x.number, x.attempts, x.manual, x.announce, x.due_at, r.state, r.next_number,"
            " EXISTS (SELECT 1 FROM routine_runs y WHERE y.routine_id = x.routine_id AND y.number > x.number AND y.ended_at IS NOT NULL) AS overtaken"
            " FROM routine_runs x JOIN routines r ON r.id = x.routine_id WHERE r.kind = 'research' AND x.ended_at IS NULL ORDER BY x.routine_id, x.number DESC")

    async def items(self, routine: str) -> dict[str, list[dict]]:
        """The finds of its last times, by the row of the time."""
        found: dict[str, list[dict]] = {}
        for r in await self._all("SELECT run_id::text, dedupe_key AS key, title, url, fields, verified_at, saved_at IS NOT NULL AS saved, skipped_at IS NOT NULL AS skipped FROM routine_items WHERE routine_id = %s AND run_id IN"
                                 " (SELECT id FROM routine_runs WHERE routine_id = %s ORDER BY number DESC LIMIT %s) ORDER BY run_id, position", (routine, routine, HISTORY)):
            found.setdefault(r["run_id"], []).append(r)
        return found

    async def to_prompt(self, since: datetime) -> list[dict]:
        """Times with something new that nobody opened and that were not yet said aloud, of routines that want that; the oldest first."""
        return await self._all(
            f"SELECT r.id::text AS routine, {_OWNER.format('a.name', 'r') if self._owners else 'NULL'} AS owner, r.title, r.delivery, x.number, x.shown, x.ended_at, x.prompt_asked_at, x.prompt_tries, x.announce FROM routine_runs x JOIN routines r ON r.id = x.routine_id"
            " WHERE r.kind = 'research' AND x.outcome = 'new' AND x.seen_at IS NULL AND x.prompted_at IS NULL AND (NOT x.manual OR x.announce) AND x.ended_at > %s"
            " AND coalesce((r.delivery->>'voice_prompt')::boolean, true) ORDER BY x.ended_at", (since,))

    async def seen(self, routine: str) -> frozenset[str]:
        return frozenset(r["key"] for r in await self._all("SELECT key FROM routine_seen WHERE routine_id = %s", (routine,)))

    async def saw(self, routine: str, keys: Sequence[str], now: datetime) -> None:
        for key in dict.fromkeys(keys):
            await self._all("INSERT INTO routine_seen (routine_id, key, tenant, at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING", (routine, key, tenancy.current_tenant(), now))
