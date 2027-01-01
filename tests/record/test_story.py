"""One conversation as a page to read, and the record of one that took place before there was a record."""
from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from app.local.egress import gate, rules
from app.local.record import backfill, story
from tests.record.test_record import CLIENT, model, rows, running  # noqa: F401 - fixtures, shared
from tests.test_client_turns import say
from tests.testdb import TEST_DATABASE_URL


def _read(schema: str, kind: str, ref: str) -> str | None:
    with psycopg.connect(TEST_DATABASE_URL, options=f"-c search_path={schema},public -c default_transaction_read_only=on") as conn:
        return story.write(conn, kind, ref, "UTC")


async def test_the_story_of_a_spoken_conversation(running, throwaway_schema):  # noqa: F811
    app, http = running
    first = await say(http, "How are you?", client=CLIENT, sure=0.93)
    talk, turn = first["sessionId"], first["turnId"]
    await http.post(f"/v1/voice/turns/{turn}/heard", json={"clauses": 9, "pauseMs": 700, "writtenMs": 210, "soundMs": 900})
    await say(http, "goodbye", talk)
    await app.state.client_sessions.settle()
    at = (await rows(app, "SELECT at FROM turn_records WHERE turn_id = %s", turn))[0]["at"]
    fact = str(uuid.uuid4())
    await rows(app, "INSERT INTO egress_log (id, tenant, kind, destination, sent, chars, digest, turn_id, at, outcome, duration_ms, allowed_by_rule) VALUES (%s, 'x', 'web_search', 'public search engines',"
                    " 'lantern market hours', 20, 'd', %s, %s, 'answered', 400, 'asked_for_a_search')", str(uuid.uuid4()), turn, at)
    await rows(app, "INSERT INTO memory_items (id, scope, person, type, content, trust, source_kind, root_id, state, created_at, valid_from) VALUES (%s, 'person', 'owner', 'semantic', 'likes green lamps',"
                    " 'user_stated', 'turn', %s, 'active', now(), now())", fact, fact)
    await rows(app, "INSERT INTO memory_events (id, actor, operation, item_ids, at, turn_id) VALUES (gen_random_uuid(), 'owner', 'write', ARRAY[%s]::uuid[], %s, %s)", fact, at, turn)
    await rows(app, "INSERT INTO tool_calls (id, turn_id, meeting_id, tool, called_at, status, result_count, duration_ms) VALUES (%s, %s, %s, 'web.search', %s, 'executed', 3, 400)", str(uuid.uuid4()), turn, talk, at.isoformat())
    await rows(app, "INSERT INTO system_health (id, sampled_at, machine, reason, changed, link_up, link_kind, router_ok, internet_ok) VALUES (gen_random_uuid(), %s, 'macbook', 'change', '{link}', false, 'wifi', false, false)", at)
    page = _read(throwaway_schema, "voice", talk)
    for part in ("How are you?", "goodbye", "1.2.3, abc1234", "user_closed", "run-7, True", "how sure speech to text was: 0.93", "sound 1.6 s (pause 0.7 s, written down 0.2 s", "answered by llm, because no_rule",
                 "tool web.search : executed, 3 found, 0.4 s", "| public search engines | lantern market hours | asked_for_a_search | answered 0.4 s |", "| add | likes green lamps | owner write |",
                 "| macbook | link | DOWN wifi |", "2 by the person, 2 by Vox", f"trace {turn.replace('-', '')}"):
        assert part in page, part
    assert story.NOT_KEPT not in page.split("## Agents")[1]
    assert _read(throwaway_schema, "voice", str(uuid.uuid4())) is None


async def test_an_older_conversation_says_what_was_not_kept_then(running, throwaway_schema):  # noqa: F811
    app, _http = running
    talk, turn, trace = str(uuid.uuid4()), str(uuid.uuid4()), "2026-05-01T10:00:00Z"
    await rows(app, "INSERT INTO meetings (id, title, status, origin, started_at, ended_at) VALUES (%s, 'Conversation', 'done', 'wake', %s, '2026-05-01T10:01:00Z')", talk, trace)
    await rows(app, "INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at, ended_at) VALUES (%s, %s, 1, 'Where does the lanternwort grow?', %s, '2026-05-01T10:00:02Z')", turn, talk, trace)
    await rows(app, "INSERT INTO replies (id, meeting_id, turn_n, text, full_text, created_at) VALUES (%s, %s, 1, 'By the river.', 'By the river.', '2026-05-01T10:00:02Z')", str(uuid.uuid4()), talk)
    for n, (kind, ms, more) in enumerate((("turn", 1000, {"route": "llm", "ended": "complete"}), ("pause", 600, {}), ("first_audio", 1400, {}), ("model_call", 900, {"model": "small:4b", "first_token_ms": 300}))):
        await rows(app, "INSERT INTO trace_records (trace_id, span_id, name, kind, started_at, duration_ms, status, attributes) VALUES (%s, %s, %s, %s, %s, %s, 'ok', %s)", turn.replace("-", ""), f"{n:016x}", kind, kind, trace, ms,
                   json.dumps(more))
    with psycopg.connect(TEST_DATABASE_URL, options=f"-c search_path={throwaway_schema},public") as conn:
        assert backfill.fill(conn, "voice", talk, {"test_run_id": "run-9", "travel_mode": "true"}) == 1
        conn.commit()
        assert backfill.fill(conn, "voice", talk) == 0                       # again, it changes nothing
    page = _read(throwaway_schema, "voice", talk)
    for part in ("filled in afterwards", "| How it ended | not kept then |", "| App and commit | not kept then, not kept then |", "how sure speech to text was: not kept then", "first sound 2.0 s (pause 0.6 s, written down not kept then, first token 0.3 s",
                 "answered by llm, model", "| Model: reply | small:4b |", "| Test run, travel mode | run-9, True |"):
        assert part in page, part
    assert page.count("Not kept then.") == 2                                 # what went out, and the computers


@pytest.mark.parametrize("name, copy", [("voxscribe", False), ("voxscribe_dev", False), ("vox_observability_replay", True), ("a_replay_of_it", False), ("_replay", False)])
def test_it_is_only_filled_in_in_a_copy(name, copy):
    assert backfill.is_copy(name) is copy


def test_the_rule_is_that_of_the_turn_and_else_that_of_the_work():
    from app.local import cause

    with cause.because(cause.ASK, "q1"):
        assert rules.of(gate.PAGE) == "page_found_or_given"
        rules.note(rules.YES)
        assert rules.of(gate.WEB_SEARCH) == rules.of(gate.PAGE) == "said_yes"
    with cause.because(cause.ROUTINE, "r1"):
        assert rules.of(gate.WEB_SEARCH) == "their_routine"
    assert rules.of(gate.PHONE) == "notices_to_the_phone_on"
    kinds = {value for name, value in vars(gate).items() if name.isupper() and isinstance(value, str) and name not in ("LINE", "NOT_RECORDED", "FAILED", "STOPPED")}
    assert kinds == set(rules._BY_KIND)                                       # a new way out gets a rule
