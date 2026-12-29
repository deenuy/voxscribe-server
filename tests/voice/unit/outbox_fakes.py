"""An outbox in memory with the interface the due-item scheduler uses. The real one's SQL is tested against Postgres in
tests/outbox/."""
from __future__ import annotations

import dataclasses
import uuid

from app.local.outbox import store as o

NOT_TOLD = (o.REFUSED, o.FAILED)


class MemoryOutbox:
    def __init__(self) -> None:
        self.rows: dict[str, o.Notice] = {}
        self.said: dict[tuple[str, str], str] = {}          # (id, channel) -> the state of its last try

    async def put(self, *, key, kind, ref, now, about_at, until_at, text=None):
        for row in self.rows.values():
            if row.key == key:
                return row, False
        row = o.Notice(str(uuid.uuid4()), key, kind, ref, text, o.OPEN, about_at, until_at)
        self.rows[row.id] = row
        return row, True

    async def begin(self, notice_id, channel, now, *, state=o.ASKED, reason=None):
        if self.said.get((notice_id, channel), o.REFUSED) not in NOT_TOLD:
            return False
        self.said[notice_id, channel] = state
        return True

    async def give(self, notice_id, now):
        if self.said.get((notice_id, o.VOICE)) == o.ASKED:
            self.said[notice_id, o.VOICE] = o.GIVEN
            return True
        return await self.begin(notice_id, o.VOICE, now, state=o.GIVEN)

    async def ask_banner(self, notice, now, *, quiet=False):
        return await self.begin(notice.id, o.BANNER, now, reason=o.QUIET if quiet else None)

    async def receipt(self, notice_id, channel, state, now, *, reason=None):
        self.said[notice_id, channel] = state
        if state not in NOT_TOLD:
            self.rows[notice_id] = dataclasses.replace(self.rows[notice_id], state=o.TOLD, told_at=now)
        return self.rows[notice_id]

    async def about(self, kind, ref):
        return next((r for r in self.rows.values() if (r.kind, r.ref) == (kind, ref)), None)

    async def lapse(self, now):
        return []
