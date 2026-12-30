"""The rows of routines (migrations 048, 071 and 074), in the tenant's scope. No word of theirs goes to a log or an event."""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.context import zone

ACTIVE, PAUSED = "active", "paused"
NEW, NOTHING_NEW, FAILED, NETWORK_OFF = "new", "nothing_new", "failed", "network_off"
MOST = 3                        # active at a time (VOX-AGT-012 item 5)
HISTORY = 30
WEB, RESEARCH = "web", "research"       # the kind: one answer of Ask, or research.py
OK, PARTIAL, EMPTY = "ok", "partial", "empty"       # how a time of research ended, beside FAILED
SAVE, SKIP, UP, DOWN = "save", "skip", "up", "down"     # what a person says of a find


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
    item_type: str = "job_posting"
    filters: dict = field(default_factory=dict)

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


_COLUMNS = ("id::text, title, task, searches, about, days, at_minute, zone, thread_id::text, state, next_number, next_at, created_at,"
            " kind, sources, template, max_items, dedupe, quiet_if_empty, delivery, budget, item_type, filters")
_RUN = ("id::text, number, due_at, started_at, ended_at, outcome, found, shown, ask_run_id::text, attempts, error, summary, counts, seen_at, manual,"
        " failure_told, prompt_asked_at, prompt_tries, prompted_at, status, outputs")


def _routine(r: dict) -> Routine:
    return Routine(**{**r, "searches": tuple(r["searches"]), "days": tuple(r["days"]), "sources": tuple(r["sources"])})


class Store:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Store:
        return cls(app.state.store.pool)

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
                " kind, sources, template, max_items, dedupe, quiet_if_empty, delivery, budget, item_type, filters)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (r.id, tenancy.current_tenant(), r.title, r.task, list(r.searches), r.about, list(r.days), r.at_minute, r.zone, r.thread_id, r.state,
                 r.next_number, r.next_at, now, now, r.kind, list(r.sources), r.template, r.max_items, r.dedupe, r.quiet_if_empty, Jsonb(r.delivery), Jsonb(r.budget), r.item_type, Jsonb(r.filters)))
        except UniqueViolation:
            return False
        return True

    async def get(self, routine: str) -> Routine | None:
        rows = await self._all(f"SELECT {_COLUMNS} FROM routines WHERE id = %s", (routine,))
        return _routine(rows[0]) if rows else None

    async def all(self) -> list[Routine]:
        return [_routine(r) for r in await self._all(f"SELECT {_COLUMNS} FROM routines ORDER BY state, created_at DESC")]

    async def named(self, title: str) -> Routine | None:
        rows = await self._all(f"SELECT {_COLUMNS} FROM routines WHERE lower(title) = lower(%s)", (title,))
        return _routine(rows[0]) if rows else None

    async def in_thread(self, thread: str) -> bool:
        return bool(await self._all("SELECT 1 FROM routines WHERE thread_id = %s LIMIT 1", (thread,)))

    async def active(self) -> int:
        return (await self._all("SELECT count(*) AS n FROM routines WHERE state = 'active'"))[0]["n"]

    async def set(self, routine: str, now: datetime, **values) -> Routine | None:
        """`values` are columns, named by this program and never by a caller."""
        values = {k: list(v) if isinstance(v, tuple) else Jsonb(v) if isinstance(v, dict) else v for k, v in values.items()}
        names = ", ".join(f"{k} = %({k})s" for k in values)
        rows = await self._all(f"UPDATE routines SET {names}, changed_at = %(now)s WHERE id = %(id)s RETURNING {_COLUMNS}", {**values, "now": now, "id": routine})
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

    async def try_once(self, routine: str, number: int, due: datetime, now: datetime, *, manual: bool = False) -> tuple[str, int] | None:
        """(the row of this time, how often it was begun with this one). None: it has ended."""
        rows = await self._all(
            "INSERT INTO routine_runs (id, tenant, routine_id, number, due_at, started_at, attempts, manual) VALUES (%s, %s, %s, %s, %s, %s, 1, %s)"
            " ON CONFLICT (routine_id, number) DO UPDATE SET started_at = EXCLUDED.started_at, attempts = routine_runs.attempts + 1"
            " WHERE routine_runs.ended_at IS NULL RETURNING id::text, attempts", (str(uuid.uuid4()), tenancy.current_tenant(), routine, number, due, now, manual))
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

    async def keep(self, run: str, routine: str, items: Sequence[dict], now: datetime) -> None:
        """What one time found, in its order: {key, title, url, fields, evidence, score, reason}. Twice is once."""
        for position, x in enumerate(items):
            await self._all("INSERT INTO routine_items (id, tenant, run_id, routine_id, position, dedupe_key, title, url, fields, verified_at, evidence, score, reason)"
                            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (run_id, dedupe_key) DO NOTHING",
                            (str(uuid.uuid4()), tenancy.current_tenant(), run, routine, position, x["key"], x["title"], x["url"], Jsonb(x["fields"]), now,
                             Jsonb(x.get("evidence") or {}), x.get("score"), x.get("reason") or ""))

    async def items(self, routine: str) -> dict[str, list[dict]]:
        """The finds of its last times, by the row of the time."""
        found: dict[str, list[dict]] = {}
        for r in await self._all("SELECT i.run_id::text, i.dedupe_key AS key, i.title, i.url, i.fields, i.verified_at, i.evidence, i.score, i.reason,"
                                 " (SELECT array_agg(f.action ORDER BY f.action) FROM routine_item_feedback f WHERE f.routine_id = i.routine_id AND f.item_key = i.dedupe_key) AS feedback"
                                 " FROM routine_items i WHERE i.routine_id = %s AND i.run_id IN"
                                 " (SELECT id FROM routine_runs WHERE routine_id = %s ORDER BY number DESC LIMIT %s) ORDER BY i.run_id, i.position", (routine, routine, HISTORY)):
            found.setdefault(r["run_id"], []).append(r)
        return found

    async def to_prompt(self, since: datetime) -> list[dict]:
        """Times with something new that nobody opened and that were not yet said aloud, of routines that want that; the oldest first."""
        return await self._all(
            "SELECT r.id::text AS routine, r.title, r.delivery, x.number, x.shown, x.ended_at, x.prompt_asked_at, x.prompt_tries FROM routine_runs x JOIN routines r ON r.id = x.routine_id"
            " WHERE r.kind = 'research' AND x.outcome = 'new' AND x.seen_at IS NULL AND x.prompted_at IS NULL AND NOT x.manual AND x.ended_at > %s"
            " AND coalesce((r.delivery->>'voice_prompt')::boolean, true) ORDER BY x.ended_at", (since,))

    async def seen(self, routine: str) -> frozenset[str]:
        return frozenset(r["key"] for r in await self._all("SELECT key FROM routine_seen WHERE routine_id = %s", (routine,)))

    async def saw(self, routine: str, keys: Sequence[str], now: datetime) -> None:
        for key in dict.fromkeys(keys):
            await self._all("INSERT INTO routine_seen (routine_id, key, tenant, at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING", (routine, key, tenancy.current_tenant(), now))

    # ── the harness (migration 074) ──────────────────────────────────────────

    async def step(self, run: str, node: str, now: datetime, *, key: str = "", round_: int = 0, status: str = "ok", model: str | None = None,
                   latency_ms: int = 0, error: str | None = None) -> None:
        """What one step of a time did, or one find in it. Codes and numbers only. Done again after a stop, it is the same row."""
        await self._all("INSERT INTO routine_run_steps (run_id, tenant, node, item_key, round, status, model, latency_ms, error, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                        " ON CONFLICT (run_id, node, item_key, round) DO UPDATE SET status = EXCLUDED.status, model = EXCLUDED.model, latency_ms = EXCLUDED.latency_ms,"
                        " error = EXCLUDED.error, at = EXCLUDED.at", (run, tenancy.current_tenant(), node, key, round_, status, model, latency_ms, error, now))

    async def steps(self, run: str) -> list[dict]:
        return await self._all("SELECT node, item_key, round, status, model, tokens, latency_ms, error, at FROM routine_run_steps WHERE run_id = %s ORDER BY at, node, item_key", (run,))

    async def checked(self, run: str, results: Sequence[tuple[str, bool, dict]], now: datetime) -> None:
        for name, passed, detail in results:
            await self._all("INSERT INTO routine_eval_results (run_id, tenant, name, passed, detail, at) VALUES (%s, %s, %s, %s, %s, %s)"
                            " ON CONFLICT (run_id, name) DO UPDATE SET passed = EXCLUDED.passed, detail = EXCLUDED.detail, at = EXCLUDED.at",
                            (run, tenancy.current_tenant(), name, passed, Jsonb(detail), now))

    async def checks(self, run: str) -> list[dict]:
        return await self._all("SELECT name, passed, detail, at FROM routine_eval_results WHERE run_id = %s ORDER BY name", (run,))

    async def feedback(self, routine: str, key: str, action: str, now: datetime) -> bool:
        """False: this routine never found such a thing. Saying the opposite takes the earlier word back."""
        if not await self._all("SELECT 1 FROM routine_items WHERE routine_id = %s AND dedupe_key = %s LIMIT 1", (routine, key)):
            return False
        against = {SAVE: SKIP, SKIP: SAVE, UP: DOWN, DOWN: UP}[action]
        await self._all("DELETE FROM routine_item_feedback WHERE routine_id = %s AND item_key = %s AND action = %s", (routine, key, against))
        await self._all("INSERT INTO routine_item_feedback (routine_id, tenant, item_key, action, at) VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                        (routine, tenancy.current_tenant(), key, action, now))
        return True

    async def quality(self, routine: str, since: datetime) -> list[dict]:
        """Week by week, the newest first: how the times ended, what the checks said, and what the person said of the finds. Numbers only."""
        weeks: dict[str, dict] = {}

        def of(at: datetime) -> dict:
            year, week, _ = at.isocalendar()
            return weeks.setdefault(f"{year}-W{week:02d}", dict.fromkeys(("runs", "ok", "partial", "empty", "failed", "items", "checksPassed", "checksFailed", "saved", "skipped"), 0))

        for x in await self._all("SELECT started_at, status, outcome, shown FROM routine_runs WHERE routine_id = %s AND started_at > %s", (routine, since)):
            w = of(x["started_at"])
            w["runs"], w["items"] = w["runs"] + 1, w["items"] + x["shown"]
            if (how := FAILED if x["outcome"] == FAILED else x["status"]) in w:
                w[how] += 1
        for x in await self._all("SELECT y.started_at, e.passed FROM routine_eval_results e JOIN routine_runs y ON y.id = e.run_id WHERE y.routine_id = %s AND y.started_at > %s", (routine, since)):
            of(x["started_at"])["checksPassed" if x["passed"] else "checksFailed"] += 1
        for x in await self._all("SELECT action, at FROM routine_item_feedback WHERE routine_id = %s AND at > %s", (routine, since)):
            if x["action"] in (SAVE, SKIP):
                of(x["at"])["saved" if x["action"] == SAVE else "skipped"] += 1
        return [{"week": k, **v} for k, v in sorted(weeks.items(), reverse=True)]

    async def unended(self) -> list[dict]:
        """Times of research without an end, with what their routine says now: to take up again after a start of the engine, or to end."""
        return await self._all(
            "SELECT x.id::text AS run, x.routine_id::text AS routine, x.number, x.attempts, x.manual, x.due_at, r.state, r.next_number FROM routine_runs x JOIN routines r ON r.id = x.routine_id"
            " WHERE r.kind = 'research' AND x.ended_at IS NULL ORDER BY x.started_at")
