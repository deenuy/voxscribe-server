"""The rows of what was agreed and what came of it (migration 046, VOX-RSP-001). The words of the person and of a page are in rows
only: a log line and an event hold identifiers, states and counts.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.local import tenancy

log = logging.getLogger("app.local.responsibilities")

ACTIVE, PAUSED, FAILING, DONE, CANCELLED = "active", "paused", "failing", "done", "cancelled"
LIVE, LOOKED_AFTER = (ACTIVE, PAUSED, FAILING), (ACTIVE, FAILING)
PERSON, ENGINE = "person", "engine"
BY_EVENT, BY_DATE = "event", "date"
LOOKED, NO_SOURCE, NETWORK_OFF = "looked", "no_source", "network_off"
HAPPENED, ANNOUNCED, RUMOUR, DENIED, UNCHECKED = "happened", "announced", "rumour", "denied", "unchecked"
OPINION, OLD, OTHER_ONE = "opinion", "old", "other"
SIGNS = (HAPPENED, ANNOUNCED, RUMOUR)
TOLD, ALREADY, BEFORE, REPEATS, NOT_A_SIGN, ENDED = "told", "already", "before", "repeats", "not_a_sign", "ended"
CHANGED = "responsibility.changed"
MOST_WATCHES = 50
KEPT_DAYS = 90                      # after its end

_WATCH = ("id::text, words, subject, role, event, event_words, state, every_s, until_at, wakes, feed, created_at, next_look, next_look_at, good_at,"
          " asked_at, ended_at, ended_by")
_FINDING = "id::text, key, source, publisher, title, url, published_at, found_at, record, kind, rests_on, fate"


@dataclass(frozen=True)
class Watch:
    id: str
    words: str
    subject: str
    role: str | None
    event: str
    event_words: str | None
    state: str
    every_s: int
    until_at: datetime | None
    wakes: bool
    feed: str | None
    created_at: datetime
    next_look: int                  # the number of the next look
    next_look_at: datetime | None   # when it is due, to be shown
    good_at: datetime | None
    asked_at: datetime | None
    ended_at: datetime | None
    ended_by: str | None

    @property
    def live(self) -> bool:
        return self.state in LIVE


@dataclass(frozen=True)
class SourceState:
    source: str
    tried_at: datetime | None = None
    good_at: datetime | None = None
    next_at: datetime | None = None
    failures: int = 0
    error: str | None = None


@dataclass(frozen=True)
class Finding:
    id: str
    key: str
    source: str
    publisher: str
    title: str
    url: str
    published_at: datetime | None
    found_at: datetime
    record: bool
    kind: str
    rests_on: str | None
    fate: str


@dataclass(frozen=True)
class Looks:
    """Counted over the attempts, and nothing else."""

    done: int = 0                   # a source answered
    failed: int = 0
    last_at: datetime | None = None         # the last one that was done
    found: int = 0


def _utc(row) -> list:
    return [v.astimezone(UTC) if isinstance(v, datetime) else v for v in row]


def tell_app(watch_id: str, state: str) -> None:
    from app.local import events

    events.publish(CHANGED, {"responsibilityId": watch_id, "state": state})


class Store:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Store:
        return cls(app.state.store.pool)

    @asynccontextmanager
    async def transaction(self):
        async with self._pool.connection() as conn:
            async with conn.transaction():
                yield conn
            await conn.commit()

    async def _rows(self, sql: str, params=(), conn=None) -> list[list]:
        if conn is None:
            async with self.transaction() as own:
                return await self._rows(sql, params, own)
        return [_utc(row) for row in await (await conn.execute(sql, params)).fetchall()]

    # ── a watch ──────────────────────────────────────────────────────────────

    async def create(self, *, words: str, subject: str, role: str | None, event: str, event_words: str | None, every_s: int,
                     until_at: datetime | None, now: datetime) -> tuple[Watch, bool]:
        """(the watch, whether it is new). The same one twice is one."""
        async with self.transaction() as conn:
            made = await self._rows(
                "INSERT INTO responsibilities (id, tenant, kind, words, subject, role, event, event_words, state, every_s, until_at, created_at,"
                " next_look_at, changed_at) VALUES (%s, %s, 'watching', %s, %s, %s, %s, %s, 'active', %s, %s, %s, %s, %s)"
                f" ON CONFLICT DO NOTHING RETURNING {_WATCH}",
                (str(uuid.uuid4()), tenancy.current_tenant(), words, subject, role, event, event_words, every_s, until_at, now, now, now), conn)
            if made:
                await self._note(conn, made[0][0], ACTIVE, PERSON, None, now)
                log.info("responsibilities: new id=%s", made[0][0])
                return Watch(*made[0]), True
            return (await self.same(subject, role, event, event_words, conn)), False

    async def same(self, subject: str, role: str | None, event: str, event_words: str | None, conn=None) -> Watch | None:
        found = await self._rows(f"SELECT {_WATCH} FROM responsibilities WHERE state = ANY(%s) AND lower(subject) = lower(%s) AND COALESCE(role, '') = %s"
                                 " AND event = %s AND COALESCE(lower(event_words), '') = lower(%s)", (list(LIVE), subject, role or "", event, event_words or ""), conn)
        return Watch(*found[0]) if found else None

    async def get(self, watch_id: str, conn=None, *, lock: bool = False) -> Watch | None:
        found = await self._rows(f"SELECT {_WATCH} FROM responsibilities WHERE id = %s{' FOR UPDATE' if lock else ''}", (watch_id,), conn)
        return Watch(*found[0]) if found else None

    async def live(self) -> list[Watch]:
        return [Watch(*row) for row in await self._rows(f"SELECT {_WATCH} FROM responsibilities WHERE state = ANY(%s) ORDER BY created_at", (list(LIVE),))]

    async def ended(self, since: datetime | None = None, limit: int = 20) -> list[Watch]:
        return [Watch(*row) for row in await self._rows(
            f"SELECT {_WATCH} FROM responsibilities WHERE state IN ('done', 'cancelled') AND ended_at >= COALESCE(%s, '-infinity') ORDER BY ended_at DESC LIMIT %s",
            (since, limit))]

    async def _note(self, conn, watch_id: str, state: str, by: str, reason: str | None, now: datetime) -> None:
        await conn.execute("INSERT INTO responsibility_states (tenant, responsibility_id, state, caused_by, reason, at) VALUES (%s, %s, %s, %s, %s, %s)",
                           (tenancy.current_tenant(), watch_id, state, by, reason, now))

    async def changes(self, watch_id: str) -> list[tuple[str, str, str | None, datetime]]:
        """(state, who, a code why, when), the oldest first."""
        return [tuple(row) for row in await self._rows("SELECT state, caused_by, reason, at FROM responsibility_states WHERE responsibility_id = %s ORDER BY at, id", (watch_id,))]

    async def move(self, watch_id: str, state: str, by: str, now: datetime, *, reason: str | None = None, next_look_at: datetime | None = None,
                   conn=None) -> Watch | None:
        """A change of state with who caused it. The same state again changes nothing. A watch that ends takes with it what of it was
        not told yet, unless the engine ended it: then the end is what there is to tell."""
        if conn is None:
            async with self.transaction() as own:
                after = await self.move(watch_id, state, by, now, reason=reason, next_look_at=next_look_at, conn=own)
            if after is not None:
                tell_app(watch_id, after.state)
            return after
        before = await self.get(watch_id, conn, lock=True)
        if before is None or before.state == state:
            return before
        ends = state in (DONE, CANCELLED)
        await conn.execute("UPDATE responsibilities SET state = %s, changed_at = %s, ended_at = %s, ended_by = %s, next_look_at = COALESCE(%s, next_look_at)"
                           " WHERE id = %s", (state, now, now if ends else None, (PERSON if by == PERSON else reason) if ends else None, next_look_at, watch_id))
        await self._note(conn, watch_id, state, by, reason, now)
        if by == PERSON and state in (CANCELLED, PAUSED):
            await conn.execute("UPDATE notifications SET state = 'withdrawn', lease_until = NULL WHERE kind = 'watch' AND ref = %s AND state IN ('open', 'taken')", (watch_id,))
        return await self.get(watch_id, conn)

    async def set(self, watch_id: str, now: datetime, conn=None, **values) -> Watch | None:
        """every_s, wakes, feed, next_look, next_look_at, good_at, asked_at, until_at."""
        assert set(values) <= {"every_s", "wakes", "feed", "next_look", "next_look_at", "good_at", "asked_at", "until_at"}
        found = await self._rows(f"UPDATE responsibilities SET {', '.join(f'{k} = %s' for k in values)}, changed_at = %s WHERE id = %s RETURNING {_WATCH}",
                                 (*values.values(), now, watch_id), conn)
        return Watch(*found[0]) if found else None

    # ── looks ────────────────────────────────────────────────────────────────

    async def attempt(self, conn, watch_id: str, number: int, *, due_at: datetime, started_at: datetime, ended_at: datetime, outcome: str, found: int,
                      told: int, again_s: int | None) -> None:
        await conn.execute("INSERT INTO responsibility_attempts (id, tenant, responsibility_id, number, due_at, started_at, ended_at, outcome, found, told, again_s)"
                           " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                           (str(uuid.uuid4()), tenancy.current_tenant(), watch_id, number, due_at, started_at, ended_at, outcome, found, told, again_s))

    async def answered(self, watch_id: str, number: int, conn=None) -> tuple[bool, int | None]:
        """(whether that look was made, in how many seconds it wanted the next one)."""
        row = await self._rows("SELECT again_s FROM responsibility_attempts WHERE responsibility_id = %s AND number = %s", (watch_id, number), conn)
        return (True, row[0][0]) if row else (False, None)

    async def last_looks(self, watch_id: str, most: int) -> list[dict]:
        """The newest first: {number, started_at, ended_at, outcome, found}."""
        rows = await self._rows("SELECT number, started_at, ended_at, outcome, found FROM responsibility_attempts WHERE responsibility_id = %s ORDER BY number DESC LIMIT %s", (watch_id, most))
        return [dict(zip(("number", "started_at", "ended_at", "outcome", "found"), row, strict=True)) for row in rows]

    async def looks(self, watch_id: str) -> Looks:
        row = (await self._rows("SELECT count(*) FILTER (WHERE outcome = 'looked'), count(*) FILTER (WHERE outcome <> 'looked'),"
                                " max(ended_at) FILTER (WHERE outcome = 'looked'), COALESCE(sum(found), 0)::int FROM responsibility_attempts"
                                " WHERE responsibility_id = %s", (watch_id,)))[0]
        return Looks(*row)

    async def sources(self, watch_id: str, conn=None) -> dict[str, SourceState]:
        rows = await self._rows("SELECT source, tried_at, good_at, next_at, failures, error FROM responsibility_sources WHERE responsibility_id = %s", (watch_id,), conn)
        return {row[0]: SourceState(*row) for row in rows}

    async def save_source(self, conn, watch_id: str, s: SourceState) -> None:
        await conn.execute(
            "INSERT INTO responsibility_sources (responsibility_id, tenant, source, tried_at, good_at, next_at, failures, error)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (responsibility_id, source) DO UPDATE SET tried_at = EXCLUDED.tried_at,"
            " good_at = EXCLUDED.good_at, next_at = EXCLUDED.next_at, failures = EXCLUDED.failures, error = EXCLUDED.error",
            (watch_id, tenancy.current_tenant(), s.source, s.tried_at, s.good_at, s.next_at, s.failures, s.error))

    # ── what was found ───────────────────────────────────────────────────────

    async def findings(self, watch_id: str, *, limit: int = 500, conn=None) -> list[Finding]:
        """The newest last."""
        rows = await self._rows(f"SELECT * FROM (SELECT {_FINDING} FROM responsibility_findings WHERE responsibility_id = %s"
                                " ORDER BY found_at DESC, id LIMIT %s) f ORDER BY found_at, published_at", (watch_id, limit), conn)
        return [Finding(*row) for row in rows]

    async def finding(self, finding_id: str) -> Finding | None:
        found = await self._rows(f"SELECT {_FINDING} FROM responsibility_findings WHERE id = %s", (finding_id,))
        return Finding(*found[0]) if found else None

    async def save_findings(self, conn, watch_id: str, findings: Sequence[Finding]) -> None:
        for f in findings:
            await conn.execute(
                "INSERT INTO responsibility_findings (id, tenant, responsibility_id, key, source, publisher, title, url, published_at, found_at,"
                " record, kind, rests_on, fate) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (responsibility_id, key) DO UPDATE SET kind = EXCLUDED.kind, rests_on = EXCLUDED.rests_on, fate = EXCLUDED.fate",
                (f.id, tenancy.current_tenant(), watch_id, f.key, f.source, f.publisher, f.title, f.url, f.published_at, f.found_at, f.record,
                 f.kind, f.rests_on, f.fate))


async def sweep(conn) -> int:
    """A watch goes, with all that belongs to it, some time after its end."""
    gone = await conn.execute("DELETE FROM responsibilities WHERE ended_at < now() - make_interval(days => %s)", (KEPT_DAYS,))
    return gone.rowcount


def month_without(w: Watch, now: datetime, after: timedelta) -> bool:
    return now - max(w.created_at, w.asked_at or w.created_at) >= after
