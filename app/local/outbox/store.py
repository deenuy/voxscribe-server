"""The rows of the outbox (migration 043) and the only ways their state changes.

    put()       write it down; the same key twice is one row
    take()      one worker has it for a while (a lease that runs out by itself)
    begin()     about to use a channel. None when that channel has or may have told it already
    give()      the words are going out now, by voice
    receipt()   what came back: said, shown, seen, refused, failed. The same receipt twice changes nothing
    lapse()     leases and given lines that nobody reported on; and what is too late to tell

A receipt of a reminder or a brief also settles its own row, in the same transaction, so the two never disagree.
Nothing here logs or publishes a word: the event `notification.changed` carries an identifier and a state.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.local import tenancy

log = logging.getLogger("app.local.outbox")

REMINDER, TIMER, BRIEF, INTERVIEW, APPOINTMENT, WATCH, ROUTINE, WORK = "reminder", "timer", "brief", "interview", "appointment", "watch", "routine", "work"
OPEN, TAKEN, TOLD, SEEN, WITHDRAWN, MISSED = "open", "taken", "told", "seen", "withdrawn", "missed"
VOICE, BANNER, LIST, PHONE = "voice", "banner", "list", "phone"
ASKED, GIVEN, SHOWN, SAID, REFUSED, FAILED, UNKNOWN = "asked", "given", "shown", "said", "refused", "failed", "unknown"

RECEIPTS = (SHOWN, SAID, SEEN, REFUSED, FAILED)
CHANGED = "notification.changed"
QUIET = "quiet_hours"                   # the reason of a banner that makes no sound
RECEIPT_WAIT = timedelta(minutes=2)     # a line that was given and not reported on: nobody knows any more
LISTED_FOR = timedelta(days=7)
NOT_SHOWN = ("not_allowed", "not_signed", "not_shown")     # why a Mac showed no banner: nobody has seen it
AGAIN_FOR, AGAIN_AT_ONCE, MOST_BANNERS = timedelta(days=1), 3, 3
TEXT_DAYS, ROW_DAYS = 30, 90

_COLUMNS = "id::text, key, kind, ref, text, state, about_at, until_at, next_at, lease_until, attempts, told_at, seen_at, created_at"
_WAITS = "state IN ('open', 'taken')"


@dataclass(frozen=True)
class Notice:
    id: str
    key: str
    kind: str
    ref: str
    text: str | None
    state: str
    about_at: datetime
    until_at: datetime
    next_at: datetime | None = None
    lease_until: datetime | None = None
    attempts: int = 0
    told_at: datetime | None = None
    seen_at: datetime | None = None
    created_at: datetime | None = None

    @property
    def waits(self) -> bool:
        return self.state in (OPEN, TAKEN)


@dataclass(frozen=True)
class Try:
    channel: str
    state: str
    reason: str | None
    began_at: datetime
    ended_at: datetime | None = None


def _notice(row) -> Notice:
    """Times in UTC: the database gives them in the zone of its session, where an hour more is an hour on the wall."""
    return Notice(*(v.astimezone(UTC) if isinstance(v, datetime) else v for v in row))


def _publish(kind: str, payload: dict) -> None:
    from app.local import events

    events.publish(kind, payload)


class Outbox:
    def __init__(self, pool, *, publish: Callable[[str, dict], None] = _publish) -> None:
        self._pool, self._publish = pool, publish

    @classmethod
    def for_app(cls, app) -> Outbox:
        """The tenant's in scope. A test may put its own in app.state.outbox."""
        return getattr(app.state, "outbox", None) or cls(app.state.store.pool)

    @asynccontextmanager
    async def _transaction(self):
        async with self._pool.connection() as conn:
            async with conn.transaction():
                yield conn
            await conn.commit()

    @staticmethod
    async def _notices(conn, sql: str, params=()) -> list[Notice]:
        return [_notice(row) for row in await (await conn.execute(sql, params)).fetchall()]

    def _tell(self, *notices: Notice) -> None:
        for n in notices:
            self._publish(CHANGED, {"notificationId": n.id, "kind": n.kind, "state": n.state})

    # ── writing it down ──────────────────────────────────────────────────────

    async def put(self, *, key: str, kind: str, ref: str, now: datetime, about_at: datetime, until_at: datetime,
                  text: str | None = None, conn=None) -> tuple[Notice, bool]:
        """(the row, whether it is new). One that was withdrawn is new again. With `conn`, inside the caller's own
        transaction."""
        if conn is None:
            async with self._transaction() as own:
                return await self.put(key=key, kind=kind, ref=ref, now=now, about_at=about_at, until_at=until_at,
                                      text=text, conn=own)
        made = await self._notices(
            conn, "INSERT INTO notifications (id, tenant, key, kind, ref, text, about_at, until_at, created_at)"
                  f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (key) DO UPDATE SET state = 'open', next_at = NULL,"
                  f" until_at = EXCLUDED.until_at WHERE notifications.state = 'withdrawn' RETURNING {_COLUMNS}",
            (str(uuid.uuid4()), tenancy.current_tenant(), key, kind, ref, text, about_at, until_at, now))
        if made:
            log.info("outbox: new id=%s kind=%s", made[0].id, kind)
            return made[0], True
        return (await self._notices(conn, f"SELECT {_COLUMNS} FROM notifications WHERE key = %s", (key,)))[0], False

    # ── taking it in hand ────────────────────────────────────────────────────

    async def take(self, notice_id: str, now: datetime, lease: timedelta, *, most: int | None = None) -> Notice | None:
        """For one caller only, until the lease runs out. `most`: how often it may be tried at all."""
        async with self._transaction() as conn:
            taken = await self._notices(
                conn, "UPDATE notifications SET state = 'taken', lease_until = %s, next_at = NULL, attempts = attempts + 1"
                      " WHERE id = %s AND until_at > %s AND (%s::int IS NULL OR attempts < %s)"
                      " AND (state = 'open' AND (next_at IS NULL OR next_at <= %s)"
                      f" OR state = 'taken' AND lease_until <= %s) RETURNING {_COLUMNS}",
                (now + lease, notice_id, now, most, most, now, now))
        return taken[0] if taken else None

    async def hold(self, notice_id: str, until: datetime) -> None:
        """Keep a row that is taken a while longer."""
        async with self._transaction() as conn:
            await conn.execute("UPDATE notifications SET lease_until = %s WHERE id = %s AND state = 'taken'", (until, notice_id))

    async def let_go(self, notice_id: str, *, next_at: datetime | None = None, ref: str | None = None,
                     text: str | None = None) -> None:
        """Taken no more, and still to be told; not before `next_at`."""
        async with self._transaction() as conn:
            await conn.execute(
                "UPDATE notifications SET state = 'open', lease_until = NULL, next_at = %s, ref = COALESCE(%s, ref),"
                " text = COALESCE(%s, text) WHERE id = %s AND state IN ('open', 'taken')", (next_at, ref, text, notice_id))

    async def withdraw(self, notice_id: str) -> Notice | None:
        """There is nothing to tell any more. What was told stays told."""
        async with self._transaction() as conn:
            gone = await self._notices(
                conn, "UPDATE notifications SET state = 'withdrawn', lease_until = NULL"
                      f" WHERE id = %s AND {_WAITS} RETURNING {_COLUMNS}", (notice_id,))
        self._tell(*gone)
        return gone[0] if gone else None

    # ── a channel ────────────────────────────────────────────────────────────

    async def begin(self, notice_id: str, channel: str, now: datetime, *, state: str = ASKED,
                    reason: str | None = None) -> bool:
        """Note that `channel` is used now, before it is. False when it has told it, or may have."""
        async with self._transaction() as conn:
            made = await conn.execute(
                "INSERT INTO notification_tries (id, tenant, notification_id, channel, state, reason, began_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (str(uuid.uuid4()), tenancy.current_tenant(), notice_id, channel, state, reason, now))
        return made.rowcount == 1

    async def ask_banner(self, notice: Notice, now: datetime, *, quiet: bool = False) -> bool:
        """A banner is wanted: whoever can show one is told, and finds it in `banners()` also when they come later."""
        asked = await self.begin(notice.id, BANNER, now, reason=QUIET if quiet else None)
        if asked:
            self._tell(notice)
        return asked

    async def banners_again(self, now: datetime, *, quiet: bool = False) -> None:
        """The app was started, and its Mac may show banners now that it refused before: the signature was put right, or the person
        allowed them. What it refused since yesterday and nobody has opened is asked for once more, the newest few, three times at most."""
        async with self._transaction() as conn:
            refused = await self._notices(
                conn, f"SELECT {_COLUMNS} FROM notifications n WHERE state = 'open' AND until_at > %s AND created_at > %s"
                      " AND (SELECT t.state = 'failed' AND t.reason = ANY(%s) FROM notification_tries t WHERE t.notification_id = n.id AND t.channel = 'banner'"
                      " ORDER BY t.began_at DESC LIMIT 1)"
                      " AND (SELECT count(*) FROM notification_tries t WHERE t.notification_id = n.id AND t.channel = 'banner') < %s"
                      " ORDER BY created_at DESC LIMIT %s", (now, now - AGAIN_FOR, list(NOT_SHOWN), MOST_BANNERS, AGAIN_AT_ONCE))
        for notice in refused:
            await self.begin(notice.id, BANNER, now, reason=QUIET if quiet else None)

    async def for_phone(self, now: datetime, *, most_tries: int, limit: int = 5) -> list[Notice]:
        """What was put on the screen, was told nowhere and did not go to the phone yet."""
        async with self._transaction() as conn:
            return await self._notices(
                conn, f"SELECT {_COLUMNS} FROM notifications n WHERE state = 'open' AND until_at > %s AND (next_at IS NULL OR next_at <= %s)"
                      " AND EXISTS (SELECT 1 FROM notification_tries t WHERE t.notification_id = n.id AND t.channel IN ('banner', 'list'))"
                      " AND NOT EXISTS (SELECT 1 FROM notification_tries t WHERE t.notification_id = n.id AND t.channel = 'phone' AND t.state <> 'failed')"
                      " AND (SELECT count(*) FROM notification_tries t WHERE t.notification_id = n.id AND t.channel = 'phone') < %s ORDER BY about_at LIMIT %s",
                (now, now, most_tries, limit))

    async def phone_ended(self, notice_id: str, reason: str | None, now: datetime) -> None:
        """The phone's server took it (that is no proof that anybody read it: the row still waits), or it failed with a code."""
        async with self._transaction() as conn:
            await conn.execute("UPDATE notification_tries SET state = %s, reason = %s, ended_at = %s WHERE notification_id = %s AND channel = 'phone' AND state = 'asked'",
                               ("failed" if reason else "accepted", reason, now, notice_id))

    async def give(self, notice_id: str, now: datetime) -> bool:
        """The line goes out by voice now. False when it went out before and nobody said that it was not heard."""
        async with self._transaction() as conn:
            asked = await conn.execute(
                "UPDATE notification_tries SET state = 'given', began_at = %s"
                " WHERE notification_id = %s AND channel = 'voice' AND state = 'asked'", (now, notice_id))
        return asked.rowcount == 1 or await self.begin(notice_id, VOICE, now, state=GIVEN)

    async def receipt(self, notice_id: str, channel: str, state: str, now: datetime, *,
                      reason: str | None = None) -> Notice | None:
        """What `channel` reports. None for a notification that is not there."""
        async with self._transaction() as conn:
            found = await self._notices(conn, f"SELECT {_COLUMNS} FROM notifications WHERE id = %s FOR UPDATE", (notice_id,))
            if not found:
                return None
            before = found[0]
            # A late "said" for a line nobody knew about any more is still the truth.
            tried = await conn.execute(
                "UPDATE notification_tries SET state = %s, reason = COALESCE(%s, reason), ended_at = %s"
                " WHERE notification_id = %s AND channel = %s AND state NOT IN ('refused', 'failed', 'seen')"
                " AND NOT (state IN ('said', 'shown') AND %s <> 'seen')",
                (state, reason, now, notice_id, channel, state))
            if tried.rowcount == 0 and state == SEEN:           # opened in the app's own list, which was never asked
                await conn.execute(
                    "INSERT INTO notification_tries (id, tenant, notification_id, channel, state, began_at, ended_at)"
                    " VALUES (%s, %s, %s, %s, 'seen', %s, %s) ON CONFLICT DO NOTHING",
                    (str(uuid.uuid4()), tenancy.current_tenant(), notice_id, channel, now, now))
            elif tried.rowcount == 0:
                return before
            after = await self._settle(conn, before, channel, state, now)
        log.info("outbox: id=%s kind=%s channel=%s receipt=%s reason=%s state=%s", notice_id, after.kind, channel, state,
                 reason, after.state)
        if after.state != before.state:
            self._tell(after)
        return after

    async def _settle(self, conn, before: Notice, channel: str, state: str, now: datetime) -> Notice:
        if state == SEEN:
            change, params = "state = 'seen', seen_at = %s, told_at = COALESCE(told_at, %s)", (now, now)
        elif state in (SAID, SHOWN):
            change, params = "state = 'told', told_at = %s", (now,)
        else:
            change, params = "state = 'open'", ()
        wanted = "state <> 'seen'" if state == SEEN else f"({_WAITS} OR state = 'missed' AND %s IN ('said', 'shown'))"
        changed = await self._notices(
            conn, f"UPDATE notifications SET {change}, lease_until = NULL, next_at = NULL WHERE id = %s AND {wanted}"
                  f" RETURNING {_COLUMNS}", (*params, before.id, *(() if state == SEEN else (state,))))
        after = changed[0] if changed else before
        if before.kind in (REMINDER, TIMER):
            await self._settle_reminder(conn, after, channel, state)
        elif before.kind == BRIEF:
            await conn.execute("UPDATE briefs SET offered_at = %s WHERE id::text = %s",
                               (None if channel == VOICE and after.waits else now, before.ref))
        return after

    @staticmethod
    async def _settle_reminder(conn, notice: Notice, channel: str, state: str) -> None:
        """`spoken` is true once somebody reported the end of the line, and a line is owed to the next conversation until
        the person has it. A banner without a sound in the quiet hours does not count for that (VOX-TLS-008 item 5)."""
        if channel == VOICE:
            await conn.execute("UPDATE reminders SET spoken = spoken OR %s, speak_owed = %s WHERE id = %s",
                               (state == SAID, state in (REFUSED, FAILED) and notice.waits, notice.ref))
        elif state in (SEEN, SHOWN):
            await conn.execute(
                "UPDATE reminders SET speak_owed = FALSE WHERE id = %s AND (%s OR NOT EXISTS (SELECT 1 FROM"
                " notification_tries WHERE notification_id = %s AND channel = 'banner' AND reason = %s))",
                (notice.ref, state == SEEN, notice.id, QUIET))

    async def lapse(self, now: datetime) -> list[Notice]:
        """Lines that were given and never reported on become "unknown", and what is too late to tell "missed"."""
        async with self._transaction() as conn:
            await conn.execute("UPDATE notification_tries SET state = 'unknown', ended_at = %s WHERE channel = 'voice'"
                               " AND state = 'given' AND began_at <= %s", (now, now - RECEIPT_WAIT))
            late = await self._notices(conn, "UPDATE notifications SET state = 'missed', lease_until = NULL"
                                             f" WHERE {_WAITS} AND until_at <= %s RETURNING {_COLUMNS}", (now,))
        self._tell(*late)
        return late

    # ── reading ──────────────────────────────────────────────────────────────

    async def get(self, notice_id: str) -> Notice | None:
        async with self._transaction() as conn:
            found = await self._notices(conn, f"SELECT {_COLUMNS} FROM notifications WHERE id = %s", (notice_id,))
        return found[0] if found else None

    async def about_key(self, key: str) -> Notice | None:
        async with self._transaction() as conn:
            found = await self._notices(conn, f"SELECT {_COLUMNS} FROM notifications WHERE key = %s", (key,))
        return found[0] if found else None

    async def about(self, kind: str, ref: str) -> Notice | None:
        """The newest about this record."""
        async with self._transaction() as conn:
            found = await self._notices(conn, f"SELECT {_COLUMNS} FROM notifications WHERE kind = %s AND ref = %s"
                                              " ORDER BY created_at DESC LIMIT 1", (kind, ref))
        return found[0] if found else None

    async def all_about(self, ref: str) -> list[Notice]:
        """Everything that was told, or is to be told, about one record; the newest first."""
        async with self._transaction() as conn:
            return await self._notices(conn, f"SELECT {_COLUMNS} FROM notifications WHERE ref = %s ORDER BY created_at DESC LIMIT 100", (ref,))

    async def tries(self, notice_id: str) -> list[Try]:
        async with self._transaction() as conn:
            rows = await (await conn.execute(
                "SELECT channel, state, reason, began_at, ended_at FROM notification_tries WHERE notification_id = %s"
                " ORDER BY began_at", (notice_id,))).fetchall()
        return [Try(*row) for row in rows]

    async def waiting(self, *kinds: str) -> list[Notice]:
        """What is open or in hand, the soonest first."""
        async with self._transaction() as conn:
            return await self._notices(conn, f"SELECT {_COLUMNS} FROM notifications WHERE {_WAITS}"
                                             " AND kind = ANY(%s) ORDER BY about_at", (list(kinds),))

    async def unseen(self, now: datetime, limit: int = 50) -> list[Notice]:
        """For the app's list: what the person has not opened in the last week, whether it was told or nobody got it."""
        async with self._transaction() as conn:
            return await self._notices(conn, f"SELECT {_COLUMNS} FROM notifications WHERE state IN ('open', 'taken', 'told',"
                                             " 'missed') AND created_at > %s ORDER BY created_at DESC LIMIT %s",
                                       (now - LISTED_FOR, limit))

    async def banners(self, now: datetime) -> list[tuple[Notice, bool]]:
        """(what a banner was asked for and has not reported on, whether it makes a sound)."""
        async with self._transaction() as conn:
            rows = await (await conn.execute(
                f"SELECT {', '.join(f'n.{c}' for c in _COLUMNS.split(', '))}, t.reason IS DISTINCT FROM %s"
                " FROM notifications n JOIN notification_tries t ON t.notification_id = n.id"
                " WHERE t.channel = 'banner' AND t.state = 'asked' AND n.state IN ('open', 'taken', 'told') AND n.until_at > %s"
                " ORDER BY n.about_at", (QUIET, now))).fetchall()
        return [(_notice(row[:-1]), row[-1]) for row in rows]


async def sweep(conn) -> int:
    """Words after 30 days, rows after 90 (VOX-NTF section 5); occasions 30 days after their entry."""
    await conn.execute("UPDATE notifications SET text = NULL WHERE text IS NOT NULL"
                       " AND created_at < now() - make_interval(days => %s)", (TEXT_DAYS,))
    gone = await conn.execute("DELETE FROM notifications WHERE created_at < now() - make_interval(days => %s)", (ROW_DAYS,))
    old = await conn.execute("DELETE FROM occasions WHERE ends_at < now() - make_interval(days => %s)", (TEXT_DAYS,))
    return gone.rowcount + old.rowcount
