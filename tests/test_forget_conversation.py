"""Deleting a conversation takes all of it, from whichever side it is asked for, and nothing that the person keeps for itself
(app/local/forget_conversation.py)."""
from __future__ import annotations

import asyncio
import re
import uuid

import pytest

from app.local import forget_conversation as fc
from app.local import tenancy
from tests import test_client_turns, test_tenancy
from tests.test_client_turns import say

keys, tenant_engine = test_tenancy.keys, test_tenancy.tenant_engine     # fixtures, shared
model, running = test_client_turns.model, test_client_turns.running

WORD = "lanternwort"            # stands in everything that was said, and nowhere else
# What the person keeps, though it came from the conversation.
KEPT = {"memory_items", "reminders", "commitments", "pages", "ideas"}


async def _do(app, sql: str, *params) -> list[tuple]:
    async with app.state.store.pool.connection() as conn:
        cur = await conn.execute(sql, params)
        found = await cur.fetchall() if cur.description else []
        await conn.commit()
        return found


async def _conversation(app, *, spoken: bool = True) -> dict[str, str]:
    """One conversation with everything that can hang on it: two spoken turns that are in the history as well, or two typed ones."""
    meeting, thread, item, run, work, task, page = (str(uuid.uuid4()) for _ in range(7))
    turns = [str(uuid.uuid4()) for _ in range(2)]
    asks = [thread, str(uuid.uuid4())]
    if spoken:
        await _do(app, "INSERT INTO meetings (id, title, status, origin) VALUES (%s, 'Conversation', 'done', 'wake')", meeting)
        for n, turn in enumerate(turns, 1):
            await _do(app, "INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at) VALUES (%s, %s, %s, %s, '2026-05-01T10:00:00Z')", turn, meeting, n, f"where does {WORD} grow")
            await _do(app, "INSERT INTO replies (id, meeting_id, turn_n, text, full_text, created_at) VALUES (%s, %s, %s, %s, %s, '2026-05-01T10:00:00Z')", str(uuid.uuid4()), meeting, n, WORD, WORD)
            await _do(app, "INSERT INTO gate_records (id, event, session_id, turn_id, mode, policy_version, recorded_at) VALUES (%s, 'heard', %s, %s, 'personal', 'v1', '2026-05-01T10:00:00Z')",
                      str(uuid.uuid4()), meeting, turn)
        await _do(app, "INSERT INTO transcript_segments (id, meeting_id, start_ms, end_ms, source, text) VALUES (%s, %s, 0, 9, 'mic', %s)", str(uuid.uuid4()), meeting, WORD)
        await _do(app, "INSERT INTO summaries (meeting_id, status, overview) VALUES (%s, 'ready', %s)", meeting, WORD)
        await _do(app, "INSERT INTO tasks (id, meeting_id, title, source, title_key) VALUES (%s, %s, %s, 'ai', %s)", task, meeting, f"buy {WORD}", WORD)
        await _do(app, "INSERT INTO commitments (id, direction, what, state, source_kind, source_ref, created_at) VALUES (gen_random_uuid(), 'i_owe', %s, 'suggested', 'recording', %s, now())", WORD, task)
        await _do(app, "INSERT INTO delegate_tasks (id, session_id, request, status, result, task_id) VALUES (%s, %s, %s, 'delivered', %s, %s)", *(d := str(uuid.uuid4()), meeting, WORD, WORD, d))
        await _do(app, "INSERT INTO ideas (id, meeting_id, title) VALUES (%s, %s, %s)", str(uuid.uuid4()), meeting, f"a garden of {WORD}")
        await _do(app, "INSERT INTO conversation_notes (kind, ref, at, note) VALUES ('voice', %s, now(), %s)", meeting, WORD)
    session = meeting if spoken else f"ask:{thread}"
    for n, ask in enumerate(asks):
        await _do(app, "INSERT INTO ask_runs (id, thread_id, question, answer, modality, turn_id) VALUES (%s, %s, %s, %s, %s, %s)", ask, thread, f"where does {WORD} grow", WORD,
                  "voice" if spoken else "text", turns[n] if spoken else None)
    await _do(app, "INSERT INTO ask_actions (id, run_id, tool, args) VALUES (gen_random_uuid(), %s, 'reminder.create', jsonb_build_object('text', %s::text))", thread, WORD)
    turn = turns[0] if spoken else thread
    await _do(app, "INSERT INTO tool_calls (id, turn_id, meeting_id, tool, query, called_at) VALUES (%s, %s, %s, 'web.search', %s, '2026-05-01T10:00:00Z')", str(uuid.uuid4()), turn, session, WORD)
    await _do(app, "INSERT INTO tool_calls (id, task_id, tool, query, called_at) VALUES (%s, %s, 'web.search', %s, '2026-05-01T10:00:00Z')", str(uuid.uuid4()), run, WORD)
    await _do(app, "INSERT INTO agent_runs (id, state, origin_kind, session_id, turn_id, request, result, created_at) VALUES (%s, 'finished', 'turn', %s, %s, %s, %s, now())", run, session, turn, WORD, WORD)
    await _do(app, "INSERT INTO run_states (run_id, state, saved_at) VALUES (%s, jsonb_build_object('task', %s::text), now())", run, WORD)
    await _do(app, "INSERT INTO run_journal (run_id, seq, kind, prev_digest, digest, at) VALUES (%s, 1, 'start', '', 'd', now())", run)
    await _do(app, "INSERT INTO proposals (id, run_id, agent, tool, tool_version, side_effect, confirm, args, args_digest, read_back, state, reviewer_verdict, created_at, expires_at)"
                   " VALUES (gen_random_uuid(), %s, 'writer', 'reminder.create', '1', 'write', 'yes', '{}', 'd', %s, 'declined', 'passed', now(), now())", run, WORD)
    await _do(app, "INSERT INTO works (id, thread_id, kind, title, request, state) VALUES (%s, %s, 'research', %s, %s, 'done')", work, thread, WORD, WORD)
    await _do(app, "INSERT INTO pages (id, work_id, thread_id, kind, title, blocks) VALUES (%s, %s, %s, 'research', %s, '[]')", page, work, thread, f"All about {WORD}")
    await _do(app, "INSERT INTO notifications (id, key, kind, ref, text, about_at, until_at, created_at) VALUES (gen_random_uuid(), %s, 'work', %s, %s, now(), now(), now())", f"work:{work}:{thread}", page, WORD)
    await _do(app, "INSERT INTO conversation_notes (kind, ref, at, note) VALUES ('ask', %s, now(), %s)", thread, WORD)
    await _do(app, "INSERT INTO memory_jobs (type, payload, dedupe_key) VALUES ('extract', jsonb_build_object('thread', %s::text), %s)", thread, f"extract:{thread}")
    await _do(app, "INSERT INTO memory_uses (id, session_id, turn_id, agent, looked, rule, found, at) VALUES (gen_random_uuid(), %s, %s, 'vox', true, 'r', 1, now())", meeting if spoken else thread, turn)
    for state, source in (("active", None), ("quarantined", thread)):       # one that they approved, and one that was only proposed
        item = str(uuid.uuid4())
        await _do(app, "INSERT INTO memory_items (id, scope, person, type, content, trust, source_kind, source_ref, root_id, state, created_at, valid_from) VALUES (%s, 'person', 'owner', 'semantic', %s,"
                       " %s, %s, %s, %s, %s, now(), now())", item, f"likes {WORD} {state}", "user_stated" if state == "active" else "agent_inferred", "turn" if state == "active" else "session", source, item, state)
        await _do(app, "INSERT INTO memory_lineage (item_id, turn_id, relation) VALUES (%s, %s, 'source')", item, turn)
    await _do(app, "INSERT INTO reminders (id, text, fire_at, created_session_id, created_turn_id) VALUES (%s, %s, now() + interval '1 day', %s, %s)", str(uuid.uuid4()), f"water the {WORD}", session, turn)
    await _do(app, "INSERT INTO commitments (id, direction, what, state, source_kind, source_ref, created_at) VALUES (gen_random_uuid(), 'i_owe', %s, 'open', 'turn', %s, now())", WORD, turn)
    return {"meeting": meeting, "thread": thread, "run": run, "work": work, "turn": turn, "page": page}


async def _where(app, *needles: str) -> dict[str, int]:
    """Every table in which one of these stands, in any column, with how many rows."""
    found = {}
    tables = await _do(app, "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'")
    for (table,) in tables:
        ((n,),) = await _do(app, f'SELECT count(*) FROM "{table}" t WHERE t::text ~ %s', "|".join(re.escape(x) for x in needles))
        if n:
            found[table] = n
    return found


# ── each direction ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/v1/ask/recent/ask/{thread}", "/v1/meetings/{meeting}"])
async def test_a_spoken_conversation_goes_whole_from_either_side(running, path):
    app, http = running
    gone, other = await _conversation(app), await _conversation(app)
    before = await _where(app, WORD)
    assert {"turns", "replies", "transcript_segments", "summaries", "tasks", "ask_runs", "tool_calls", "agent_runs", "works"} <= set(before)
    assert (await http.delete(path.format(**gone))).status_code == 204
    # Its words are left in what the person keeps, and nowhere else: of each other table exactly the other conversation is there.
    for table, number in (await _where(app, WORD)).items():
        assert table in KEPT or number * 2 == before[table], table
    assert set(await _where(app, gone["meeting"], gone["thread"], gone["run"], gone["work"], gone["turn"])) <= set(fc.STAYS)
    assert {r[0] for r in await _do(app, "SELECT content FROM memory_items WHERE content IS NOT NULL")} == {f"likes {WORD} active", f"likes {WORD} quarantined"}
    assert (await _do(app, "SELECT count(*) FROM memory_items WHERE content LIKE '%%quarantined'")) == [(1,)]        # the other one's
    assert (await _do(app, "SELECT state, count(*) FROM commitments GROUP BY 1 ORDER BY 1")) == [("open", 2), ("suggested", 1)]
    assert (await _do(app, "SELECT count(*) FROM reminders")) == [(2,)] and (await _do(app, "SELECT count(*) FROM pages")) == [(2,)]
    assert (await http.delete(path.format(**gone))).status_code == 204          # once more changes nothing
    assert (await _do(app, "SELECT count(*) FROM meetings")) == [(1,)] and (await http.get(f"/v1/ask/threads/{other['thread']}")).status_code == 200


async def test_a_typed_conversation_goes_whole(running):
    app, http = running
    gone = await _conversation(app, spoken=False)
    assert (await http.delete(f"/v1/ask/recent/ask/{gone['thread']}")).status_code == 204
    assert set(await _where(app, WORD)) <= KEPT
    assert set(await _where(app, gone["thread"], gone["run"], gone["work"])) <= set(fc.STAYS)


async def test_a_recording_is_no_conversation_and_keeps_what_hangs_on_it(running):
    app, http = running
    spoken = await _conversation(app)
    recording = str(uuid.uuid4())
    await _do(app, "INSERT INTO meetings (id, title, status, origin) VALUES (%s, 'Planning', 'done', 'recorded')", recording)
    await _do(app, "INSERT INTO transcript_segments (id, meeting_id, start_ms, end_ms, source, text) VALUES ('s1', %s, 0, 9, 'mic', 'the harbour wall')", recording)
    assert await fc.delete(app, meeting=recording) is False
    assert (await http.delete(f"/v1/ask/recent/ask/{recording}")).status_code == 204        # its id names no conversation
    await http.delete(f"/v1/meetings/{spoken['meeting']}")
    assert (await _do(app, "SELECT text FROM transcript_segments")) == [("the harbour wall",)]


# ── whose, and when ──────────────────────────────────────────────────────────


async def test_somebody_else_deletes_nothing(tenant_engine):
    http, app, as_user = tenant_engine
    ann, bob = as_user("ann"), as_user("bob")
    with tenancy.tenant_scope(tenancy.tenant_key("ann")):
        hers = await _conversation(app)
        before = await _where(app, WORD)
    for path in (f"/v1/ask/recent/ask/{hers['thread']}", f"/v1/meetings/{hers['meeting']}"):
        assert (await http.delete(path, headers=bob)).status_code == 204
    with tenancy.tenant_scope(tenancy.tenant_key("ann")):
        assert await _where(app, WORD) == before
    assert (await http.delete(f"/v1/meetings/{hers['meeting']}", headers=ann)).status_code == 204
    with tenancy.tenant_scope(tenancy.tenant_key("ann")):
        assert set(await _where(app, WORD)) <= KEPT


async def test_one_that_is_going_on_ends_and_is_written_down_by_nobody(running, model):
    app, http = running
    model.reply = [f"It grows by the {WORD} pond.", "It likes the shade."]
    first = await say(http, f"Where does {WORD} grow?")
    model.hold = asyncio.Event()                    # the next answer is in the middle when the conversation is deleted
    asked = asyncio.create_task(http.post("/v1/voice/turns", json={"text": f"and the other {WORD}?", "sessionId": first["sessionId"]}))
    while len(model.asked) < 2:
        await asyncio.sleep(0.01)
    assert (await http.delete(f"/v1/meetings/{first['sessionId']}")).status_code == 204
    await asyncio.wait({asked}, timeout=10)
    assert asked.done() and await _where(app, WORD) == {} and set(await _where(app, first["sessionId"])) <= {"trace_records"}
    model.hold = None
    again = await say(http, "Good morning.", first["sessionId"])
    assert again["sessionId"] != first["sessionId"]
    await app.state.client_sessions.settle()
    assert await _where(app, WORD) == {} and set(await _where(app, first["sessionId"])) <= {"trace_records"}       # counts and times


# ── the ledgers ──────────────────────────────────────────────────────────────


async def test_the_door_in_the_ledgers_lets_out_this_conversation_alone(running):
    import psycopg
    app, _http = running
    one, other = await _conversation(app), await _conversation(app)
    async with app.state.store.pool.connection() as conn:
        for statement in ("DELETE FROM gate_records", "UPDATE gate_records SET mode = 'x'", "TRUNCATE gate_records"):
            with pytest.raises(psycopg.errors.RestrictViolation):
                async with conn.transaction():
                    await conn.execute("SELECT set_config('voxscribe.deleted_conversation', %s, true)", (one["meeting"],))
                    await conn.execute(statement)
    await _do(app, "INSERT INTO gate_records (id, event, session_id, mode, policy_version, recorded_at) VALUES ('kept', 'heard', %s, 'senior_care', 'v1', '2026-05-01T10:00:00Z')", one["meeting"])
    await fc.delete(app, meeting=one["meeting"])
    assert {r[0] for r in await _do(app, "SELECT session_id FROM gate_records WHERE id <> 'kept'")} == {other["meeting"]}
    assert (await _do(app, "SELECT count(*) FROM gate_records WHERE id = 'kept'")) == [(1,)]         # a regulated ledger has no words, and is kept


# ── no table is forgotten ────────────────────────────────────────────────────


async def test_every_table_with_the_identifier_of_a_conversation_is_known(running):
    """A new table with such a column fails here. Put it into GOES, or into STAYS with the reason why it may stay."""
    app, _http = running
    found = {t for (t,) in await _do(app, "SELECT DISTINCT table_name FROM information_schema.columns JOIN information_schema.tables USING (table_schema, table_name)"
                                          " WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
                                          " AND (column_name ~ '(meeting|session|thread|turn|run|conversation)' OR column_name IN ('ref', 'cause_ref', 'source_ref', 'source_id', 'begun_by'))")}
    known = {t for t, _ in fc.GOES} | fc.WITH | set(fc.STAYS)
    assert found - known == set(), "what becomes of these when a conversation is deleted?"
    assert known - found - {"meetings"} == set(), "these are not there any more"


async def test_what_the_database_takes_along_it_really_takes(running):
    app, _http = running
    cascades = {t for (t,) in await _do(app, "SELECT conrelid::regclass::text FROM pg_constraint WHERE contype = 'f' AND confdeltype = 'c' AND connamespace = current_schema()::regnamespace"
                                             " AND confrelid::regclass::text IN ('meetings', 'ask_runs')")}
    assert fc.WITH == cascades
