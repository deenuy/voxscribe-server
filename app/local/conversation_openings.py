"""What was said first in conversations by voice (IDS-AST-015), for a list of them. Shown to the person alone; no log has a word of it."""
from __future__ import annotations

from app.local.models import Meeting, MeetingListResponse

MOST = 140                      # letters of it
_GREETING = 3                   # "hey vox" alone says nothing: words that the first one has more of


class Listed(Meeting):
    opening: str | None = None  # a conversation by voice: what the person said first
    closing: str | None = None  # ... and how the last answer begins


class ListedMeetings(MeetingListResponse):
    items: list[Listed]


async def opening_words(pool, ids: list[str]) -> dict[str, str]:
    """{conversation: its first words}. The first turn with more than a greeting, else the first one with words."""
    if not ids:
        return {}
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT DISTINCT ON (meeting_id) meeting_id::text, user_text FROM turns WHERE meeting_id::text = ANY(%s) AND coalesce(user_text, '') <> ''"
            " ORDER BY meeting_id, (array_length(regexp_split_to_array(trim(user_text), '\\s+'), 1) < %s), turn_n", (ids, _GREETING))
        rows = await cur.fetchall()
    return {r[0]: _cut(" ".join(r[1].split())) for r in rows}


async def closing_words(pool, ids: list[str]) -> dict[str, str]:
    """{conversation: how the last answer begins}, as the gate let it through."""
    if not ids:
        return {}
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT DISTINCT ON (meeting_id) meeting_id::text, text FROM replies WHERE meeting_id::text = ANY(%s) AND coalesce(text, '') <> '' AND gate_category <> 'pending'"
            " ORDER BY meeting_id, turn_n DESC, created_at DESC", (ids,))
        rows = await cur.fetchall()
    return {r[0]: _cut(" ".join(r[1].split())) for r in rows}


def _cut(words: str) -> str:
    return words if len(words) <= MOST else words[:MOST].rsplit(" ", 1)[0] + " ..."
