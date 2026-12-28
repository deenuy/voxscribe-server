"""What the person promised and what they wait for (VOX-AGT-015): the rows, and the only code that
changes them.

    note()          the person's own words, spoken or typed: in force at once
    suggest_from_recordings()   tasks the engine drafted from a recording: suggestions, until accepted
    change()        the person edits, accepts, closes or drops one in the app
    close_said()    "mark that done": the one that was last said aloud, or nothing
    check_evidence()  a commitment that came from a task is done when that task is, and open again when
                    the task is not. Nothing else closes one without the person

An event and a log line hold identifiers and states only.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, timedelta

import psycopg

from app.local import tenancy
from app.local.chief_of_staff.context import telling

log = logging.getLogger("app.local.chief_of_staff.commitments")

I_OWE, OWED_TO_ME = "i_owe", "owed_to_me"
SUGGESTED, OPEN, WAITING, DONE, DROPPED = "suggested", "open", "waiting", "done", "dropped"
ACTIVE, CLOSED = (OPEN, WAITING), (DONE, DROPPED)
TURN, TYPED, RECORDING = "turn", "typed", "recording"
BY_PERSON, BY_EVIDENCE = "person", "evidence"
CHANGED = "commitment.changed"

MAX_WHAT, MAX_PERSON = 200, 80
SAID_FOR = timedelta(minutes=10)        # how long "that" means the one that was last said
SUGGEST_DAYS = 14                       # an older recording suggests nothing
_ME = ("me", "myself", "i", "you", "owner")


@dataclass(frozen=True)
class Commitment:
    id: str
    direction: str
    what: str
    person: str | None
    due_on: date | None
    state: str
    source_kind: str
    source_ref: str | None
    created_at: datetime
    closed_at: datetime | None
    closed_by: str | None

    @property
    def active(self) -> bool:
        return self.state in ACTIVE

    def days_late(self, today: date) -> int:
        return (today - self.due_on).days if self.active and self.due_on else 0

    def waiting_days(self, today: date) -> int:
        return (today - self.created_at.date()).days


_COLUMNS = ", ".join(f.name for f in fields(Commitment))
# The late ones first, then by the day they are due; those with no day last, the oldest first.
_ORDER = "ORDER BY due_on NULLS LAST, created_at, id"


def _one(row) -> Commitment:
    return Commitment(str(row[0]), *row[1:])


def _publish(commitment_id: str, state: str) -> None:
    from app.local import events

    events.publish(CHANGED, {"commitmentId": commitment_id, "state": state})


class Commitments:
    def __init__(self, pool, *, clock: Callable[[], datetime] | None = None,
                 publish: Callable[[str, str], None] = _publish) -> None:
        self._pool, self._clock, self._publish = pool, clock or (lambda: datetime.now(UTC)), publish

    @classmethod
    def for_app(cls, app) -> Commitments:
        return cls(app.state.store.pool, clock=getattr(app.state, "clock", None))

    async def _read(self, where: str = "TRUE", params: Sequence = (), order: str = _ORDER,
                    limit: int = 500) -> list[Commitment]:
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(
                f"SELECT {_COLUMNS} FROM commitments WHERE {where} {order} LIMIT {limit}", params)).fetchall()
        return [_one(row) for row in rows]

    async def _write(self, sql: str, params: Sequence) -> list[Commitment]:
        """Run a statement that returns the rows it changed, and tell the tenant's app."""
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(f"{sql} RETURNING {_COLUMNS}", params)).fetchall()
            await conn.commit()
        changed = [_one(row) for row in rows]
        for c in changed:
            log.info("commitments: id=%s state=%s source=%s", c.id, c.state, c.source_kind)
            self._publish(c.id, c.state)
        return changed

    # ── reading ──────────────────────────────────────────────────────────────

    async def get(self, commitment_id: str) -> Commitment | None:
        if (key := _uuid(commitment_id)) is None:
            return None
        found = await self._read("id = %s", (key,))
        return found[0] if found else None

    async def in_force(self, direction: str | None = None) -> list[Commitment]:
        found = await self._read("state = ANY(%s)", (list(ACTIVE),))
        return [c for c in found if direction in (None, c.direction)]

    async def in_state(self, *states: str) -> list[Commitment]:
        return await self._read("state = ANY(%s)", (list(states),))

    async def closed_since(self, since: datetime) -> list[Commitment]:
        return await self._read("state = ANY(%s) AND closed_at >= %s", (list(CLOSED), since),
                                "ORDER BY closed_at DESC, id")

    # ── the person's own ─────────────────────────────────────────────────────

    async def note(self, *, direction: str, what: str, person: str | None = None, due_on: date | None = None,
                   source_kind: str = TURN, source_ref: str | None = None) -> Commitment:
        """Keep a commitment the person stated. The same words for the same person are the one that is
        there, with the new day when one was said."""
        state = OPEN if direction == I_OWE else WAITING
        (kept,) = await self._write(
            "INSERT INTO commitments (id, tenant, direction, what, person, due_on, state, source_kind, source_ref,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (direction, lower(COALESCE(person, '')), lower(what)) WHERE state IN ('open', 'waiting')"
            " DO UPDATE SET due_on = COALESCE(EXCLUDED.due_on, commitments.due_on)",
            (str(uuid.uuid4()), tenancy.current_tenant(), direction, what, person, due_on, state, source_kind,
             source_ref, self._clock()))
        return kept

    async def change(self, commitment_id: str, **values) -> Commitment | None:
        """The person changes one: any of what, person, due_on, direction, state. A suggestion that is
        given the state open or waiting is accepted. None when there is no such commitment, and
        Duplicate when another in force says the same."""
        old = await self.get(commitment_id)
        if old is None or not values:
            return old
        state = values.get("state", old.state)
        if state in ACTIVE and "state" not in values and "direction" in values:
            values["state"] = state = OPEN if values["direction"] == I_OWE else WAITING
        if state in CLOSED:
            values |= {"closed_by": BY_PERSON, "closed_at": old.closed_at or self._clock()}
        else:
            values |= {"closed_by": None, "closed_at": None}
        names = list(values)
        try:
            changed = await self._write(
                f"UPDATE commitments SET {', '.join(f'{n} = %s' for n in names)} WHERE id = %s",
                [*(values[n] for n in names), old.id])
        except psycopg.errors.UniqueViolation:
            raise Duplicate from None
        return changed[0] if changed else None

    async def said(self, spoken: Sequence[Commitment]) -> None:
        """These were just said aloud: "that" is one of them now, and none that was said before."""
        async with self._pool.connection() as conn:
            await conn.execute("UPDATE commitments SET said_at = CASE WHEN id = ANY(%s::uuid[]) THEN %s::timestamptz END"
                               " WHERE said_at IS NOT NULL OR id = ANY(%s::uuid[])",
                               ([c.id for c in spoken], self._clock(), [c.id for c in spoken]))
            await conn.commit()

    async def close_said(self) -> list[Commitment]:
        """Close the commitment that was last said. With one it is closed; with more, or none, nothing
        changes and those that were meant are returned."""
        meant = await self._read("state = ANY(%s) AND said_at > %s", (list(ACTIVE), self._clock() - SAID_FOR))
        return [await self.close(meant[0])] if len(meant) == 1 else meant

    async def close(self, commitment: Commitment) -> Commitment:
        return await self.change(commitment.id, state=DONE) or commitment

    async def matching(self, words: str) -> list[Commitment]:
        """Those in force whose words, with the person's name, hold every telling word of `words`."""
        wanted = telling(words)
        return [c for c in await self.in_force() if wanted and wanted <= telling(f"{c.what} {c.person or ''}")]

    # ── from recordings ──────────────────────────────────────────────────────

    async def suggest_from_recordings(self) -> None:
        """Every open task the engine drafted from a recent recording is suggested, once. Suggestions of
        a recording or a task that is gone, or done, go too."""
        await self._write(
            "INSERT INTO commitments (id, tenant, direction, what, person, due_on, state, source_kind, source_ref,"
            " created_at) SELECT gen_random_uuid(), %s, CASE WHEN mine THEN 'i_owe' ELSE 'owed_to_me' END,"
            " left(title, %s), CASE WHEN mine THEN NULL ELSE left(btrim(owner), %s) END, due_date, 'suggested',"
            " 'recording', id, created_at FROM (SELECT *, owner IS NULL OR lower(btrim(owner)) = ANY(%s) AS mine"
            " FROM tasks WHERE source = 'ai' AND status <> 'done' AND created_at > %s) AS t"
            " ON CONFLICT DO NOTHING",
            (tenancy.current_tenant(), MAX_WHAT, MAX_PERSON, list(_ME), self._clock() - timedelta(days=SUGGEST_DAYS)))
        await self._write(
            "DELETE FROM commitments WHERE state = 'suggested' AND source_kind = 'recording' AND NOT EXISTS"
            " (SELECT 1 FROM tasks t WHERE t.id = source_ref AND t.status <> 'done')", ())

    async def check_evidence(self) -> None:
        """Close what its task shows to be done, and open again what it no longer shows."""
        shown = "source_kind = 'recording' AND EXISTS (SELECT 1 FROM tasks t WHERE t.id = source_ref AND t.status {} 'done')"
        await self._write(
            "UPDATE commitments SET state = 'done', closed_by = 'evidence', closed_at = %s"
            f" WHERE state IN ('open', 'waiting') AND {shown.format('=')}", (self._clock(),))
        try:
            await self._write(
                "UPDATE commitments SET state = CASE direction WHEN 'i_owe' THEN 'open' ELSE 'waiting' END,"
                " closed_by = NULL, closed_at = NULL"
                f" WHERE state = 'done' AND closed_by = 'evidence' AND {shown.format('<>')}", ())
        except psycopg.errors.UniqueViolation:
            log.info("commitments: one whose task was opened again is in force already")

    async def refresh(self) -> None:
        await self.check_evidence()
        await self.suggest_from_recordings()


class Duplicate(Exception):
    """Another commitment in force has the same words for the same person."""


def _uuid(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None
