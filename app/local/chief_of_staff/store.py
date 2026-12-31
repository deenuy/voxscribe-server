"""The briefs that were made and the settings of the chief of staff (migration 036). A brief's body and
its spoken version are the tenant's data: they are never logged and never in an event."""
from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

from app.local import tenancy
from app.local.outbox.store import BRIEF, LIST, SEEN, Outbox

log = logging.getLogger("app.local.chief_of_staff.store")

DAY, WEEK = "day", "week"
SCHEDULE, REQUEST = "schedule", "request"
READY = "brief.ready"
KEPT = 30                       # of each kind

_BRIEF = "id, kind, origin, for_day, made_at, body, spoken, heard_at"


@dataclass(frozen=True)
class Brief:
    id: str
    kind: str
    origin: str
    for_day: date
    made_at: datetime
    body: dict[str, Any]
    spoken: str
    heard_at: datetime | None


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    brief_time: time = time(6, 30)          # until the person sets their own
    place: str | None = None
    last_day: date | None = None


def _brief(row) -> Brief:
    return Brief(str(row[0]), *row[1:])


def _publish(kind: str, payload: dict) -> None:
    from app.local import events

    events.publish(kind, payload)


class ChiefStore:
    def __init__(self, pool, *, clock: Callable[[], datetime] | None = None,
                 publish: Callable[[str, dict], None] = _publish) -> None:
        self._pool, self._clock, self._publish = pool, clock or (lambda: datetime.now(UTC)), publish

    @classmethod
    def for_app(cls, app) -> ChiefStore:
        return cls(app.state.store.pool, clock=getattr(app.state, "clock", None))

    async def _rows(self, sql: str, params=()) -> list[tuple]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, params)
            rows = await cur.fetchall() if cur.description else []
            await conn.commit()
        return rows

    # ── briefs ───────────────────────────────────────────────────────────────

    async def keep(self, *, kind: str, origin: str, for_day: date, made_at: datetime, body: dict,
                   spoken: str) -> Brief:
        rows = await self._rows(
            "INSERT INTO briefs (id, tenant, kind, origin, for_day, made_at, body, spoken)"
            f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_BRIEF}",
            (str(uuid.uuid4()), tenancy.current_tenant(), kind, origin, for_day, made_at, json.dumps(body), spoken))
        await self._rows("DELETE FROM briefs WHERE kind = %s AND id NOT IN (SELECT id FROM briefs WHERE kind = %s"
                         " ORDER BY made_at DESC LIMIT %s)", (kind, kind, KEPT))
        made = _brief(rows[0])
        self._publish(READY, {"briefId": made.id, "kind": kind})
        return made

    async def rewrite(self, brief_id: str, *, body: dict, spoken: str) -> Brief | None:
        """The same brief with newer figures. No event: nothing new was made."""
        rows = await self._rows(f"UPDATE briefs SET body = %s, spoken = %s WHERE id = %s RETURNING {_BRIEF}",
                                (json.dumps(body), spoken, brief_id))
        return _brief(rows[0]) if rows else None

    async def latest(self, kind: str = DAY) -> Brief | None:
        rows = await self._rows(f"SELECT {_BRIEF} FROM briefs WHERE kind = %s ORDER BY made_at DESC LIMIT 1", (kind,))
        return _brief(rows[0]) if rows else None

    async def scheduled(self, most: int) -> list[Brief]:
        """The newest that were made by themselves."""
        return [_brief(row) for row in await self._rows(f"SELECT {_BRIEF} FROM briefs WHERE origin = %s ORDER BY made_at DESC LIMIT %s", (SCHEDULE, most))]

    async def claim_offer(self, today: date) -> Brief | None:
        """Today's scheduled brief that nobody was told of yet, once."""
        rows = await self._rows(
            "UPDATE briefs SET offered_at = %s WHERE id = (SELECT id FROM briefs WHERE kind = 'day' AND for_day = %s"
            " ORDER BY made_at DESC LIMIT 1) AND origin = 'schedule' AND offered_at IS NULL AND heard_at IS NULL"
            f" RETURNING {_BRIEF}", (self._clock(), today))
        return _brief(rows[0]) if rows else None

    async def not_offered(self, brief_id: str) -> None:
        await self._rows("UPDATE briefs SET offered_at = NULL WHERE id = %s", (brief_id,))

    async def heard(self, brief_id: str) -> None:
        now = self._clock()
        await self._rows("UPDATE briefs SET heard_at = %s WHERE id = %s", (now, brief_id))
        outbox = Outbox(self._pool, publish=self._publish)
        if (notice := await outbox.about(BRIEF, brief_id)) is not None:
            await outbox.receipt(notice.id, LIST, SEEN, now)

    async def told_until(self, today: date) -> datetime | None:
        """Up to when the person knows what happened: the last brief they heard, or the last one of an
        earlier day, which was on the screen."""
        rows = await self._rows("SELECT max(made_at) FROM briefs WHERE kind = 'day'"
                                " AND (heard_at IS NOT NULL OR for_day < %s)", (today,))
        return rows[0][0]

    # ── settings ─────────────────────────────────────────────────────────────

    async def settings(self) -> Settings:
        rows = await self._rows("SELECT enabled, brief_time, place, last_day FROM chief_of_staff_settings")
        return Settings(*rows[0]) if rows else Settings()

    async def save_settings(self, *, enabled: bool, brief_time: time, place: str | None,
                            local_now: datetime) -> Settings:
        """Keep them. Turned on, or moved, after the time has passed, the first brief is tomorrow's."""
        old = await self.settings()
        last_day = old.last_day
        if enabled and (not old.enabled or brief_time != old.brief_time) and local_now.time() >= brief_time:
            last_day = local_now.date()
        rows = await self._rows(
            "INSERT INTO chief_of_staff_settings (tenant, enabled, brief_time, place, last_day)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET enabled = EXCLUDED.enabled,"
            " brief_time = EXCLUDED.brief_time, place = EXCLUDED.place, last_day = EXCLUDED.last_day"
            " RETURNING enabled, brief_time, place, last_day",
            (tenancy.current_tenant(), enabled, brief_time, place, last_day))
        return Settings(*rows[0])

    async def claim_day(self, today: date) -> bool:
        """Take today's scheduled brief in hand. True for one caller only."""
        return bool(await self._rows(
            "UPDATE chief_of_staff_settings SET last_day = %s WHERE enabled AND (last_day IS NULL OR last_day < %s)"
            " RETURNING id", (today, today)))
