"""The settings of the check-ins and each one that was made (migration 063)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime

LAST = 20               # none repeats any of these
MADE, SHOWN, REPLIED, SNOOZED, IGNORED, BLOCKED = "made", "shown", "replied", "snoozed", "ignored", "blocked"
GOOD, HELP, LATER = "good", "help", "later"


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    interval_min: int = 60
    from_hour: int = 9
    to_hour: int = 21
    spoken: bool = False
    snoozed_until: datetime | None = None
    next_due_at: datetime | None = None
    slowed_on: date | None = None
    strained_on: date | None = None
    quiet_weekdays: tuple[int, ...] = ()        # Monday is 0
    back_on: date | None = None


@dataclass(frozen=True)
class Stretch:
    """Quiet days, both ends in it."""

    id: str
    from_day: date
    to_day: date
    label: str


@dataclass(frozen=True)
class Checkin:
    id: str
    made_at: datetime
    text: str
    style: str
    state: str
    reply: str


_SETTINGS = "enabled, interval_min, from_hour, to_hour, spoken, snoozed_until, next_due_at, slowed_on, strained_on, quiet_weekdays, back_on"
_ROW = "id, made_at, text, style, state, reply"


def is_id(text: str) -> bool:
    try:
        return str(uuid.UUID(text)) == text.lower()
    except (ValueError, AttributeError, TypeError):
        return False


class Checkins:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Checkins:
        return cls(app.state.store.pool)

    async def _one(self, sql: str, params=()):
        async with self._pool.connection() as conn:
            return await (await conn.execute(sql, params)).fetchone()

    async def _do(self, sql: str, params=()) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(sql, params)

    async def settings(self) -> Settings:
        row = await self._one(f"SELECT {_SETTINGS} FROM checkin_settings")
        return Settings(*row[:9], tuple(row[9]), row[10]) if row else Settings()

    async def save(self, *, enabled: bool, interval_min: int, from_hour: int, to_hour: int, spoken: bool) -> Settings:
        """What the person chose. A change begins the count anew: the next one is due an interval from now."""
        await self._do(
            "INSERT INTO checkin_settings (only_row, enabled, interval_min, from_hour, to_hour, spoken) VALUES (TRUE, %s, %s, %s, %s, %s)"
            " ON CONFLICT (only_row) DO UPDATE SET enabled = EXCLUDED.enabled, interval_min = EXCLUDED.interval_min, from_hour = EXCLUDED.from_hour,"
            " to_hour = EXCLUDED.to_hour, spoken = EXCLUDED.spoken, next_due_at = NULL", (enabled, interval_min, from_hour, to_hour, spoken))
        return await self.settings()

    async def set(self, **columns) -> None:
        """One or more of the columns that the person's own settings are not."""
        assert set(columns) <= {"next_due_at", "snoozed_until", "slowed_on", "strained_on", "quiet_weekdays", "back_on"}
        names = list(columns)
        await self._do(
            f"INSERT INTO checkin_settings (only_row, {', '.join(names)}) VALUES (TRUE, {', '.join(['%s'] * len(names))})"
            f" ON CONFLICT (only_row) DO UPDATE SET {', '.join(f'{n} = EXCLUDED.{n}' for n in names)}", tuple(columns[n] for n in names))

    # ── quiet days ───────────────────────────────────────────────────────────

    async def stretches(self) -> list[Stretch]:
        """Those that are not over since yesterday, the soonest first."""
        async with self._pool.connection() as conn:
            rows = await (await conn.execute("SELECT id, from_day, to_day, label FROM quiet_days WHERE to_day >= current_date - 1 ORDER BY from_day, to_day")).fetchall()
        return [Stretch(str(r[0]), *r[1:]) for r in rows]

    async def add_stretch(self, from_day: date, to_day: date, label: str) -> None:
        await self._do("INSERT INTO quiet_days (id, from_day, to_day, label) VALUES (%s, %s, %s, %s)", (str(uuid.uuid4()), from_day, to_day, label))

    async def drop_stretch(self, stretch_id: str) -> bool:
        return is_id(stretch_id) and await self._one("DELETE FROM quiet_days WHERE id = %s RETURNING id", (stretch_id,)) is not None

    async def end_stretches(self, today: date) -> None:
        """One that holds today ended yesterday; one that began today is gone."""
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM quiet_days WHERE from_day = %s", (today,))
            await conn.execute("UPDATE quiet_days SET to_day = %s::date - 1 WHERE from_day < %s AND to_day >= %s", (today, today, today))

    # ── each one ─────────────────────────────────────────────────────────────

    async def make(self, text: str, style: str, mood: str = "", mood_source: str = "") -> str:
        made = str(uuid.uuid4())
        await self._do("INSERT INTO checkins (id, text, style, mood, mood_source) VALUES (%s, %s, %s, %s, %s)", (made, text, style, mood, mood_source))
        return made

    async def last(self, n: int = LAST) -> list[Checkin]:
        """The newest first."""
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(f"SELECT {_ROW} FROM checkins ORDER BY made_at DESC LIMIT %s", (n,))).fetchall()
        return [Checkin(str(r[0]), *r[1:]) for r in rows]

    async def get(self, checkin_id: str) -> Checkin | None:
        row = await self._one(f"SELECT {_ROW} FROM checkins WHERE id = %s", (checkin_id,)) if is_id(checkin_id) else None
        return Checkin(str(row[0]), *row[1:]) if row else None

    async def show(self, checkin_id: str, device: str) -> Checkin | None:
        """For the first device that asks, and no other. None: another has it, or it is too old to show."""
        row = await self._one(
            f"UPDATE checkins SET state = 'shown', shown_by = %s WHERE id = %s AND state = 'made' AND made_at > now() - interval '3 minutes' RETURNING {_ROW}",
            (device[:60], checkin_id)) if is_id(checkin_id) else None
        return Checkin(str(row[0]), *row[1:]) if row else None

    async def settle(self, checkin_id: str, state: str, *, reply: str = "", only_from: tuple[str, ...] = (MADE, SHOWN)) -> bool:
        row = await self._one(
            "UPDATE checkins SET state = %s, reply = %s, settled_at = now() WHERE id = %s AND state = ANY(%s) RETURNING id",
            (state, reply, checkin_id, list(only_from))) if is_id(checkin_id) else None
        return row is not None

    async def say(self, checkin_id: str) -> str | None:
        """Its words, to be said aloud: once, and only for one that a device is showing now."""
        row = await self._one(
            "UPDATE checkins SET spoken_at = now() WHERE id = %s AND state = 'shown' AND spoken_at IS NULL AND made_at > now() - interval '5 minutes' RETURNING text",
            (checkin_id,)) if is_id(checkin_id) else None
        return row[0] if row else None

    async def lapse(self) -> None:
        """What nobody showed in time was blocked. What was shown: answered when the person wrote or spoke to Vox afterwards, otherwise ignored."""
        async with self._pool.connection() as conn:
            await conn.execute("UPDATE checkins c SET state = 'replied', settled_at = now() WHERE state = 'shown'"
                               " AND EXISTS (SELECT 1 FROM ask_runs r WHERE r.created_at > c.made_at AND r.created_at < c.made_at + interval '15 minutes')")
            await conn.execute("UPDATE checkins SET state = 'blocked', settled_at = now() WHERE state = 'made' AND made_at < now() - interval '3 minutes'")
            await conn.execute("UPDATE checkins SET state = 'ignored', settled_at = now() WHERE state = 'shown' AND made_at < now() - interval '4 minutes'")

    async def recent_unanswered(self, minutes: int = 15) -> str | None:
        """The words of one that was shown lately and not answered: a conversation that begins now may be the answer to it."""
        row = await self._one("SELECT text FROM checkins WHERE state = 'shown' AND made_at > now() - make_interval(mins => %s) ORDER BY made_at DESC LIMIT 1", (minutes,))
        return row[0] if row else None

    # ── what the gate reads ──────────────────────────────────────────────────

    async def talked_since(self, since: datetime) -> bool:
        """Whether the person and Vox wrote or spoke with each other since then."""
        row = await self._one("SELECT 1 FROM ask_runs WHERE created_at > %s LIMIT 1", (since,))
        return row is not None

    async def in_calendar(self, now: datetime, until: datetime) -> bool:
        """Something in the calendar runs now or begins before `until`. Read from what the look ahead keeps: times only."""
        row = await self._one("SELECT 1 FROM occasions WHERE state <> 'withdrawn' AND starts_at < %s AND ends_at > %s LIMIT 1", (until, now))
        return row is not None

    async def day_shape(self, now: datetime, end_of_day: datetime) -> str:
        """In general words only: how full the rest of the day is."""
        row = await self._one("SELECT count(*) FROM occasions WHERE state <> 'withdrawn' AND starts_at BETWEEN %s AND %s", (now, end_of_day))
        left = row[0] if row else 0
        return "busy" if left >= 3 else "open" if left == 0 else ""
