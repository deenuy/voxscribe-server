"""A piece of work for a specialist, and its rows (migration 082).

    Delegate    what the engine hands over         -> put()
    AgentEvent  how it stands on the way           <- Task.event()
    AgentResult what comes back                    <- finish()

A worker holds a row by a lease. Every write of the worker names its lease, and the row takes it only while that lease is the row's own and
the work is still open: a worker that was away too long, or whose work the engine took back (`withdraw`), writes nothing any more. So of
two that could tell a result, one can. Times are the database's own, so that two processes never differ about them.
"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import tenancy

QUEUED, WORKING, DONE, FAILED, CANCELLED, WITHDRAWN = "queued", "working", "done", "failed", "cancelled", "withdrawn"
OPEN = (QUEUED, WORKING)
OK, PARTIAL, EMPTY, NEEDS_INPUT = "ok", "partial", "empty", "needs_input"
LEASE_S, BEAT_S = 60, 15
MOST_TRIES = 3
WORKER_GONE_S = 90              # a worker that said nothing for so long is not there


@dataclass(frozen=True)
class Delegate:
    task_id: str
    agent_id: str               # the specialist's id in its file
    goal: str
    inputs: dict = field(default_factory=dict)
    deadline: datetime | None = None
    reply_to: dict = field(default_factory=dict)
    key: str = ""               # the same key is the same work. Empty: the task's own id
    shadow: bool = False


@dataclass(frozen=True)
class AgentEvent:
    task_id: str
    state: str
    step: str
    progress: dict


@dataclass(frozen=True)
class AgentResult:
    task_id: str
    agent_id: str
    status: str                 # ok, partial, empty, failed, needs_input
    summary: str = ""
    items: tuple[dict, ...] = ()
    voice_line: str = ""
    evidence_ref: str = ""      # where the quotes behind the facts are: the task's own row, item by item
    more: dict = field(default_factory=dict)        # what only the engine's side of this specialist reads

    def as_dict(self) -> dict:
        return asdict(self) | {"items": list(self.items)}


@dataclass(frozen=True)
class Task:
    id: str
    agent: str
    spec_version: int
    key: str
    goal: str
    inputs: dict
    reply_to: dict
    shadow: bool
    state: str
    step: str
    progress: dict
    status: str | None
    result: dict | None
    error: str | None
    attempts: int
    memory_version: int | None
    cancel_asked: bool
    deadline: datetime | None
    created_at: datetime
    started_at: datetime | None
    ended_at: datetime | None

    @property
    def open(self) -> bool:
        return self.state in OPEN

    def event(self) -> AgentEvent:
        return AgentEvent(self.id, self.state, self.step, self.progress)


_COLUMNS = ("id::text, agent, spec_version, key, goal, inputs, reply_to, shadow, state, step, progress, status, result, error, attempts, memory_version,"
            " cancel_asked, deadline, created_at, started_at, ended_at")


class Tasks:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Tasks:
        return cls(app.state.store.pool)

    async def _rows(self, sql: str, params: Sequence | dict = ()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else []
            await conn.commit()
        return rows

    # ── the engine's side ────────────────────────────────────────────────────

    async def put(self, d: Delegate, spec_version: int) -> Task:
        """Handed over once for each key: the second time it is the row that is there, open or ended, with what it was given then."""
        rows = await self._rows(f"INSERT INTO agent_tasks (id, tenant, agent, spec_version, key, goal, inputs, reply_to, shadow, deadline) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                                f" ON CONFLICT (key) DO UPDATE SET key = excluded.key RETURNING {_COLUMNS}",
                                (d.task_id, tenancy.current_tenant(), d.agent_id, spec_version, d.key or d.task_id, d.goal, Jsonb(d.inputs), Jsonb(d.reply_to), d.shadow, d.deadline))
        return Task(**rows[0])

    async def again(self, key: str) -> bool:
        """One that failed is begun anew, from its beginning, because the engine tries that time once more."""
        rows = await self._rows("UPDATE agent_tasks SET state = 'queued', status = NULL, error = NULL, result = NULL, step = '', progress = '{}', attempts = 0, cancel_asked = false, lease_by = NULL,"
                                " lease_until = NULL, not_before = NULL, ended_at = NULL, created_at = now() WHERE key = %s AND state = 'failed' RETURNING id", (key,))
        for r in rows:
            for table in ("agent_writes", "agent_checkpoints"):
                await self._rows(f"DELETE FROM {table} WHERE work_id = %s", (r["id"],))
        return bool(rows)

    async def withdraw(self, task: str, *, waited_s: float, gone_s: float) -> bool:
        """The engine takes it back, to do it by itself: when no worker began it for `waited_s`, or the one that did has been gone for
        `gone_s`. In one statement, so that a worker either has it or has lost it."""
        return bool(await self._rows("UPDATE agent_tasks SET state = 'withdrawn', ended_at = now(), lease_by = NULL, lease_until = NULL WHERE id = %s AND (state = 'queued' AND greatest(created_at, not_before) < now() - make_interval(secs => %s)"
                                     " OR state = 'working' AND lease_until < now() - make_interval(secs => %s)) RETURNING id", (task, waited_s, gone_s)))

    async def cancel(self, task: str) -> bool:
        """One that waits is over at once. One that is worked on is told at the worker's next beat."""
        return bool(await self._rows("UPDATE agent_tasks SET cancel_asked = true, state = CASE state WHEN 'queued' THEN 'cancelled' ELSE state END,"
                                     " ended_at = CASE state WHEN 'queued' THEN now() END WHERE id = %s AND state IN ('queued', 'working') RETURNING id", (task,)))

    async def get(self, task: str) -> Task | None:
        rows = await self._rows(f"SELECT {_COLUMNS} FROM agent_tasks WHERE id = %s", (task,))
        return Task(**rows[0]) if rows else None

    async def by_key(self, key: str) -> Task | None:
        rows = await self._rows(f"SELECT {_COLUMNS} FROM agent_tasks WHERE key = %s", (key,))
        return Task(**rows[0]) if rows else None

    async def lately(self, agent: str, limit: int = 20) -> list[Task]:
        return [Task(**r) for r in await self._rows(f"SELECT {_COLUMNS} FROM agent_tasks WHERE agent = %s ORDER BY created_at DESC LIMIT %s", (agent, limit))]

    async def worker(self) -> dict | None:
        """The worker that was here last: {version, beat_at, here}."""
        with tenancy.system_scope():
            rows = await self._rows("SELECT version, beat_at, beat_at > now() - make_interval(secs => %s) AS here FROM agent_workers ORDER BY beat_at DESC LIMIT 1", (WORKER_GONE_S,))
        return rows[0] if rows else None

    # ── the worker's side ────────────────────────────────────────────────────

    async def here(self, name: str, version: str) -> None:
        with tenancy.system_scope():
            await self._rows("INSERT INTO agent_workers (name, version, beat_at) VALUES (%s, %s, now()) ON CONFLICT (name) DO UPDATE SET version = excluded.version, beat_at = now()", (name, version))

    async def claim(self, agents: Sequence[str], me: uuid.UUID) -> Task | None:
        """The oldest that waits, or whose worker is gone. It is then this worker's for LEASE_S. One that is past its deadline is left: whoever
        wanted it has gone on without it."""
        rows = await self._rows(
            f"UPDATE agent_tasks SET state = 'working', lease_by = %(me)s, lease_until = now() + make_interval(secs => %(s)s), attempts = attempts + 1, started_at = coalesce(started_at, now())"
            " WHERE id = (SELECT id FROM agent_tasks WHERE agent = ANY(%(a)s) AND coalesce(deadline > now(), true) AND (state = 'queued' AND coalesce(not_before, now()) <= now() OR state = 'working' AND lease_until < now())"
            f" ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING {_COLUMNS}", {"me": me, "s": LEASE_S, "a": list(agents)})
        return Task(**rows[0]) if rows else None

    async def beat(self, task: str, me: uuid.UUID) -> bool | None:
        """Whether it shall stop; None: it is this worker's no more."""
        rows = await self._rows("UPDATE agent_tasks SET lease_until = now() + make_interval(secs => %s) WHERE id = %s AND lease_by = %s AND state = 'working' RETURNING cancel_asked", (LEASE_S, task, me))
        return rows[0]["cancel_asked"] if rows else None

    async def note(self, task: str, me: uuid.UUID, step: str, progress: dict, memory_version: int | None = None) -> bool:
        return bool(await self._rows("UPDATE agent_tasks SET step = %s, progress = %s, memory_version = coalesce(%s, memory_version) WHERE id = %s AND lease_by = %s AND state = 'working' RETURNING id",
                                     (step, Jsonb(progress), memory_version, task, me)))

    async def finish(self, task: str, me: uuid.UUID, result: AgentResult) -> bool:
        """The result, once. False: this worker does not have it any more, and nothing was written."""
        done = bool(await self._rows("UPDATE agent_tasks SET state = 'done', status = %s, result = %s, error = NULL, ended_at = now(), lease_by = NULL, lease_until = NULL"
                                     " WHERE id = %s AND lease_by = %s AND state = 'working' RETURNING id", (result.status, Jsonb(result.as_dict()), task, me)))
        return done

    async def end(self, task: str, me: uuid.UUID, state: str, error: str) -> bool:
        return bool(await self._rows("UPDATE agent_tasks SET state = %s, status = CASE %s WHEN 'failed' THEN 'failed' END, error = %s, ended_at = now(), lease_by = NULL, lease_until = NULL"
                                     " WHERE id = %s AND lease_by = %s AND state = 'working' RETURNING id", (state, state, error, task, me)))

    async def let_go(self, task: str, me: uuid.UUID, *, after_s: float = 0, tried: bool = True, error: str | None = None) -> bool:
        """Back to those that wait, with what was done until now. Not `tried`: the worker was told to stop, which is no fault of the work."""
        return bool(await self._rows("UPDATE agent_tasks SET state = 'queued', not_before = now() + make_interval(secs => %s), attempts = attempts - %s, error = coalesce(%s, error), lease_by = NULL, lease_until = NULL"
                                     " WHERE id = %s AND lease_by = %s AND state = 'working' RETURNING id", (after_s, 0 if tried else 1, error, task, me)))
