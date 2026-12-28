"""Conversations with the assistant are stored as meetings (origin 'wake') and are not recordings: the list
can leave them out or give only them, the counts keep them apart, and they are read turn by turn."""

import uuid

import pytest

from app.local.store_meetings import MeetingStore
from app.local.voice.adapters.store_postgres import SESSION_TITLE

NOW = "2026-01-02T03:04:05Z"


async def _meeting(client, title, origin, status="done"):
    pool = client._transport.app.state.store.pool
    meeting_id = str(uuid.uuid4())
    await MeetingStore(pool).create_meeting(meeting_id=meeting_id, title=title, origin=origin)
    async with pool.connection() as conn:
        await conn.execute("UPDATE meetings SET status=%s WHERE id=%s", (status, meeting_id))
        await conn.commit()
    return meeting_id


async def _turn(client, meeting_id, n, heard, reply, category="ok"):
    async with client._transport.app.state.store.pool.connection() as conn:
        await conn.execute("INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at) VALUES (%s,%s,%s,%s,%s)",
                           (str(uuid.uuid4()), meeting_id, n, heard, NOW))
        if reply is not None:
            await conn.execute("INSERT INTO replies (id, meeting_id, turn_n, text, gate_category, created_at)"
                               " VALUES (%s,%s,%s,%s,%s,%s)", (str(uuid.uuid4()), meeting_id, n, reply, category, NOW))
        await conn.commit()


@pytest.mark.asyncio
async def test_the_list_keeps_recordings_and_conversations_apart(client):
    recording = await _meeting(client, "Planning", "recorded")
    imported = await _meeting(client, "From a file", "file")
    talk = await _meeting(client, SESSION_TITLE, "wake")

    async def ids(query=""):
        answer = await client.get(f"/v1/meetings{query}")
        assert answer.status_code == 200
        return {m["id"] for m in answer.json()["items"]}

    assert await ids("?kind=recording") == {recording, imported}
    assert await ids("?kind=conversation") == {talk}
    assert await ids() == {recording, imported, talk}        # as before, for a client that does not ask
    assert await ids("?kind=recording&query=planning") == {recording}
    assert (await client.get("/v1/meetings?kind=other")).status_code in (400, 422)


@pytest.mark.asyncio
async def test_a_page_of_recordings_is_not_used_up_by_conversations(client):
    recording = await _meeting(client, "Planning", "recorded")
    for _ in range(3):
        await _meeting(client, SESSION_TITLE, "wake")
    items = (await client.get("/v1/meetings?kind=recording&limit=1")).json()["items"]
    assert [m["id"] for m in items] == [recording]


@pytest.mark.asyncio
async def test_stats_count_them_apart(client):
    await _meeting(client, "Planning", "recorded")
    await _meeting(client, SESSION_TITLE, "wake")
    await _meeting(client, SESSION_TITLE, "wake")
    await _meeting(client, SESSION_TITLE, "wake", status="processing")
    stats = (await client.get("/v1/stats")).json()
    assert (stats["meetingsTranscribed"], stats["conversations"]) == (1, 2)


@pytest.mark.asyncio
async def test_a_conversation_is_read_turn_by_turn(client):
    talk = await _meeting(client, SESSION_TITLE, "wake")
    await _turn(client, talk, 2, "and tomorrow", "", category="pending")      # still being answered
    await _turn(client, talk, 1, "what time is it", "It is three.")
    await _turn(client, talk, 3, "hello", None)
    items = (await client.get(f"/v1/meetings/{talk}/turns")).json()["items"]
    assert [(t["turn"], t["heard"], t["reply"]) for t in items] == [
        (1, "what time is it", "It is three."), (2, "and tomorrow", ""), (3, "hello", "")]
    assert (await client.get(f"/v1/meetings/{uuid.uuid4()}/turns")).status_code == 404


def test_the_title_holds_no_time_of_another_time_zone():
    assert not any(c.isdigit() for c in SESSION_TITLE)
