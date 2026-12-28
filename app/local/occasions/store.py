"""The occasions, the person's word about them, and the settings (migration 043). Identifiers, times and codes only: a title
is never written here, and nothing here logs more than a count or an identifier."""
from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from app.local import tenancy
from app.local.occasions import rules

log = logging.getLogger("app.local.occasions")

FOUND, ASKED, DUE, TOLD, CLOSED, WITHDRAWN, MISSED = "found", "asked", "due", "told", "closed", "withdrawn", "missed"
AHEAD = (FOUND, ASKED)                      # still to be told
CHANGED = "occasion.changed"
MOVED_FAR = timedelta(minutes=15)           # an entry that was told is told again only when it moved by this much

_COLUMNS = ("id::text, entry, series, starts_at, ends_at, kind, sure, rule, state, tell, step, step_at, again_at, again,"
            " told_start")


@dataclass(frozen=True)
class Entry:
    """One entry of the calendar as it was just read. `title` stays in memory."""

    entry: str
    series: str
    title: str
    calendar: str
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class Occasion:
    id: str
    entry: str
    series: str
    starts_at: datetime
    ends_at: datetime
    kind: str
    sure: str
    rule: str
    state: str
    tell: bool
    step: str | None = None
    step_at: datetime | None = None
    again_at: datetime | None = None
    again: int = 0
    told_start: datetime | None = None

    @property
    def key(self) -> str:
        """Names the occasion in the outbox: the entry, its start, and how often the person asked for it again."""
        again = f":{self.again}" if self.again else ""
        return f"calendar:{self.entry}:{int(self.starts_at.timestamp())}{again}"


@dataclass(frozen=True)
class Settings:
    interview_minutes: int | None = 60
    appointment_minutes: int | None = None
    calendars: tuple[str, ...] = ()
    listen: bool = False

    @property
    def off(self) -> bool:
        return self.interview_minutes is None and self.appointment_minutes is None

    def before(self, kind: str) -> timedelta | None:
        minutes = self.interview_minutes if kind == rules.INTERVIEW else self.appointment_minutes
        return timedelta(minutes=minutes) if minutes else None


def digest(identifier: str) -> str:
    return hashlib.sha256(identifier.encode()).hexdigest()[:32]


def series_of(identifier: str) -> str:
    """A repetition that was changed on its own carries its series' identifier before "/RID=" (EventKit)."""
    return identifier.partition("/RID=")[0]


def _publish(kind: str, payload: dict) -> None:
    from app.local import events

    events.publish(kind, payload)


class OccasionStore:
    def __init__(self, pool, *, publish: Callable[[str, dict], None] = _publish) -> None:
        self._pool, self._publish = pool, publish

    @classmethod
    def for_app(cls, app) -> OccasionStore:
        return cls(app.state.store.pool)

    @asynccontextmanager
    async def transaction(self):
        async with self._pool.connection() as conn:
            async with conn.transaction():
                yield conn
            await conn.commit()

    @staticmethod
    async def _read(conn, sql: str, params=()) -> list[Occasion]:
        # The database gives times in the zone of its session. An hour before one of those is an hour on the wall, which is
        # not an hour on the night the clocks change.
        return [Occasion(*(v.astimezone(UTC) if isinstance(v, datetime) else v for v in row))
                for row in await (await conn.execute(sql, params)).fetchall()]

    def tell(self, *changed: Occasion) -> None:
        for x in changed:
            self._publish(CHANGED, {"occasionId": x.id, "state": x.state})

    # ── following the calendar ───────────────────────────────────────────────

    async def follow(self, entries: Sequence[Entry], now: datetime, until: datetime) -> list[Occasion]:
        """Make the occasions between `now` and `until` agree with what the calendar says, and return the changed ones."""
        async with self.transaction() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('occasions'), hashtext(current_schema()))")
            settings, answers = await self._settings(conn), await self._answers(conn)
            known = await self._read(conn, f"SELECT {_COLUMNS} FROM occasions WHERE starts_at > %s AND starts_at < %s"
                                           " ORDER BY state = 'withdrawn', starts_at", (now, until))
            left = {(e.entry, e.starts_at): e for e in entries}
            changed, unmatched = [], []
            for x in known:
                entry = left.pop((x.entry, x.starts_at), None)
                if entry is None:
                    unmatched.append(x)
                elif (after := self._judged(x, entry, settings, answers)) != x:
                    changed.append(after)
            for x in unmatched:
                entry = next((e for e in left.values() if e.entry == x.entry), None)
                if entry is not None:
                    del left[entry.entry, entry.starts_at]
                    changed.append(self._judged(_moved(x, entry), entry, settings, answers))
                elif x.state != WITHDRAWN:
                    changed.append(replace(x, state=WITHDRAWN))
            for x in changed:
                await self._save(conn, x, now)
            for entry in left.values():
                if (new := self._new(entry, settings, answers)) is not None:
                    await self._insert(conn, new, now)
                    changed.append(new)
        if changed:
            log.info("occasions: %d changed", len(changed))
        self.tell(*changed)
        return changed

    @staticmethod
    def _judged(x: Occasion, entry: Entry, settings: Settings, answers: dict[str, bool]) -> Occasion:
        """The occasion as the entry stands now: its end, what it is, and whether it still has to be told."""
        v = rules.judge(entry.title, entry.calendar, said=answers.get(entry.series), calendars=settings.calendars)
        state = x.state
        if state == WITHDRAWN:                  # it is back
            told = x.told_start is not None and abs(x.told_start - x.starts_at) < MOVED_FAR
            state = TOLD if told else FOUND
        if state in AHEAD:
            state = ASKED if v.sure == rules.MAYBE else FOUND
        return replace(x, ends_at=entry.ends_at, kind=v.kind, sure=v.sure, rule=v.rule, state=state)

    @staticmethod
    def _new(entry: Entry, settings: Settings, answers: dict[str, bool]) -> Occasion | None:
        v = rules.judge(entry.title, entry.calendar, said=answers.get(entry.series), calendars=settings.calendars)
        if v.kind == rules.APPOINTMENT and settings.appointment_minutes is None:
            return None                         # nobody asked to hear of these, so nothing of them is kept
        return Occasion(str(uuid.uuid4()), entry.entry, entry.series, entry.starts_at, entry.ends_at, v.kind, v.sure, v.rule,
                        ASKED if v.sure == rules.MAYBE else FOUND, True)

    @staticmethod
    async def _insert(conn, x: Occasion, now: datetime) -> None:
        await conn.execute(
            "INSERT INTO occasions (id, tenant, entry, series, starts_at, ends_at, kind, sure, rule, state, found_at, changed_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (x.id, tenancy.current_tenant(), x.entry, x.series, x.starts_at, x.ends_at, x.kind, x.sure, x.rule, x.state, now, now))

    @staticmethod
    async def _save(conn, x: Occasion, now: datetime) -> None:
        await conn.execute(
            "UPDATE occasions SET starts_at = %s, ends_at = %s, kind = %s, sure = %s, rule = %s, state = %s, tell = %s,"
            " step = %s, step_at = %s, again_at = %s, again = %s, told_start = %s, changed_at = %s WHERE id = %s",
            (x.starts_at, x.ends_at, x.kind, x.sure, x.rule, x.state, x.tell, x.step, x.step_at, x.again_at, x.again,
             x.told_start, now, x.id))

    # ── reading and changing one ─────────────────────────────────────────────

    async def ahead(self, now: datetime) -> list[Occasion]:
        """Everything that has not begun, the soonest first, without what is gone."""
        async with self.transaction() as conn:
            return await self._read(conn, f"SELECT {_COLUMNS} FROM occasions WHERE starts_at > %s AND state <> 'withdrawn'"
                                          " ORDER BY starts_at", (now,))

    async def in_state(self, state: str) -> list[Occasion]:
        async with self.transaction() as conn:
            return await self._read(conn, f"SELECT {_COLUMNS} FROM occasions WHERE state = %s", (state,))

    async def get(self, occasion_id: str) -> Occasion | None:
        async with self.transaction() as conn:
            found = await self._read(conn, f"SELECT {_COLUMNS} FROM occasions WHERE id = %s", (occasion_id,))
        return found[0] if found else None

    async def change(self, x: Occasion, now: datetime, *, conn=None, **values) -> Occasion:
        after = replace(x, **values)
        if conn is None:
            async with self.transaction() as own:
                await self._save(own, after, now)
            self.tell(after)
        else:
            await self._save(conn, after, now)
        return after

    async def answer(self, x: Occasion, is_interview: bool, now: datetime) -> Occasion:
        """The person said what it is: kept for the entry and its series, until they say otherwise."""
        async with self.transaction() as conn:
            await conn.execute(
                "INSERT INTO occasion_answers (series, tenant, is_interview, said_at) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (series) DO UPDATE SET is_interview = EXCLUDED.is_interview, said_at = EXCLUDED.said_at",
                (x.series, tenancy.current_tenant(), is_interview, now))
            settings = await self._settings(conn)
            kind = rules.INTERVIEW if is_interview else rules.APPOINTMENT
            state = CLOSED if settings.before(kind) is None else FOUND if x.state in (*AHEAD, CLOSED) else x.state
            after = replace(x, kind=kind, sure=rules.CERTAIN, rule=rules.BY_PERSON, state=state)
            await self._save(conn, after, now)
        self.tell(after)
        return after

    # ── settings ─────────────────────────────────────────────────────────────

    @staticmethod
    async def _settings(conn) -> Settings:
        row = await (await conn.execute("SELECT interview_minutes, appointment_minutes, calendars, listen"
                                        " FROM proactive_settings")).fetchone()
        return Settings(row[0], row[1], tuple(row[2]), row[3]) if row else Settings()

    @staticmethod
    async def _answers(conn) -> dict[str, bool]:
        return dict(await (await conn.execute("SELECT series, is_interview FROM occasion_answers")).fetchall())

    async def settings(self) -> Settings:
        async with self.transaction() as conn:
            return await self._settings(conn)

    async def save_settings(self, s: Settings) -> None:
        async with self.transaction() as conn:
            await conn.execute(
                "INSERT INTO proactive_settings (tenant, interview_minutes, appointment_minutes, calendars, listen)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET interview_minutes = EXCLUDED.interview_minutes,"
                " appointment_minutes = EXCLUDED.appointment_minutes, calendars = EXCLUDED.calendars, listen = EXCLUDED.listen",
                (tenancy.current_tenant(), s.interview_minutes, s.appointment_minutes, list(s.calendars), s.listen))


def _moved(x: Occasion, entry: Entry) -> Occasion:
    """The same entry at another time. Told already: told again only when it moved far. "Remind me again" stays, unless it
    would now come after the start."""
    moved = replace(x, starts_at=entry.starts_at, ends_at=entry.ends_at)
    if x.again_at is not None and x.again_at >= entry.starts_at:
        moved = replace(moved, again_at=None)
    if x.state in (TOLD, CLOSED, DUE, MISSED) and x.tell and (x.told_start is None or abs(entry.starts_at - x.told_start) >= MOVED_FAR):
        return replace(moved, state=FOUND, step=None, step_at=None, again_at=None, again=0)
    return moved
