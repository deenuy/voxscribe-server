"""The summary of a conversation that is over: its numbers from the database, its words from the model on this machine while nobody talks."""
from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.local import record
from app.local.record import summary
from tests.record.test_record import model, rows, running  # noqa: F401 - fixtures, shared

ZERO = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)


async def _talk(app, waits: list[int], *, apart_s: int = 60, how: str = "timeout", said: str = "Where does the lanternwort grow?") -> str:
    """A spoken conversation of so many turns, each with the time that its answer was waited for."""
    talk = str(uuid.uuid4())
    await rows(app, "INSERT INTO meetings (id, title, status, origin, started_at) VALUES (%s, 'Conversation', 'done', 'wake', %s)", talk, ZERO)
    await rows(app, "INSERT INTO conversation_records (kind, ref, began_at, last_at, ended_at, end_reason) VALUES ('voice', %s, %s, %s, %s, %s)", talk, ZERO, *[ZERO + timedelta(seconds=apart_s * len(waits))] * 2, how)
    for n, wait in enumerate(waits, 1):
        turn, at = str(uuid.uuid4()), ZERO + timedelta(seconds=apart_s * (n - 1))
        await rows(app, "INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at, ended_at) VALUES (%s, %s, %s, %s, %s, %s)", turn, talk, n, said, at.isoformat(), at.isoformat())
        await rows(app, "INSERT INTO replies (id, meeting_id, turn_n, text, full_text, created_at, played_at) VALUES (%s, %s, %s, 'By the river.', 'By the river.', %s, %s)", str(uuid.uuid4()), talk, n, at.isoformat(), at.isoformat())
        await rows(app, "INSERT INTO turn_records (turn_id, kind, ref, at, ended_at, state, route, pause_ms, written_ms, token_ms, sound_ms, trace_id) VALUES (%s, 'voice', %s, %s, %s, 'complete', 'llm', 500, 100, 200, %s, %s)",
                   turn, talk, at, at, wait - 500, turn.replace("-", ""))
    return talk


async def test_the_numbers_of_a_conversation(running):  # noqa: F811
    app, _http = running
    talk = await _talk(app, [1000] * 6 + [3000, 3000, 9000, 3000, 3000, 3000])
    turns = [r["turn_id"] for r in await rows(app, "SELECT turn_id FROM turn_records ORDER BY at")]
    await rows(app, "UPDATE turn_records SET state = 'interrupted' WHERE turn_id = ANY(%s)", [turns[2], turns[-1]])
    await rows(app, "UPDATE turn_records SET state = 'failed', error_code = 'timed_out' WHERE turn_id = %s", turns[4])
    await rows(app, "INSERT INTO tool_calls (id, turn_id, meeting_id, tool, called_at, status) VALUES (%s, %s, %s, 'web.search', %s, 'executed')", str(uuid.uuid4()), turns[1], talk, ZERO.isoformat())
    await rows(app, "INSERT INTO agent_runs (id, state, origin_kind, session_id, turn_id, request, created_at) VALUES (gen_random_uuid(), 'finished', 'turn', %s, %s, 'find it', now())", talk, turns[1])
    assert await record.round(app) == 1
    [s] = await rows(app, "SELECT * FROM conversation_summary")
    assert (s["turns_user"], s["turns_vox"], s["latency_max_ms"], s["silences_over_8s"], s["errors"], s["searches"]) == (12, 12, 9000, 1, 1, 1)
    assert s["latency_p50_ms"] == 2000 and s["latency_p95_ms"] > 3000 and s["latency_drift_pct"] == 200
    assert (s["interruptions_tried"], s["interruptions_handled"]) == (2, 1)         # after the last one nothing came
    assert [a["agent"] for a in s["agents_spawned"]] == ["coordinator"]
    assert await record.round(app) == 0                                              # once


async def test_a_short_one_has_no_drift_and_one_that_goes_on_no_summary(running):  # noqa: F811
    app, _http = running
    await _talk(app, [1000, 2000])
    open_one = await _talk(app, [1000])
    await rows(app, "UPDATE conversation_records SET ended_at = NULL, end_reason = NULL WHERE ref = %s", open_one)
    await summary.numbers(app.state.store.pool, "voice", open_one)
    await record.round(app)
    [s] = await rows(app, "SELECT * FROM conversation_summary")
    assert s["latency_drift_pct"] is None and s["turns_user"] == 2


WRITTEN = """TOPIC 00:00-01:30 where the lanternwort grows
TOPIC 01:30-99:00 watering it
OPEN look for the blue one
SUMMARY They asked where it grows, and were told by the river.
TONE curious, tired, calm
Here is something that nobody asked for."""


@pytest.fixture
def writer(monkeypatch):
    """The model on this machine: what it was given, and WRITTEN as its answer."""
    given = []

    class Writer:
        def __init__(self, _settings) -> None: ...

        async def complete(self, _model, messages, **_kw):
            given.append(messages)
            return type("Done", (), {"text": WRITTEN})()
    monkeypatch.setattr(summary, "LocalModel", Writer)
    return given


async def test_its_words_come_later_and_only_while_nobody_talks(running, writer):  # noqa: F811
    app, _http = running
    await _talk(app, [1000, 1000, 1000])
    app.state.settings = dataclasses.replace(app.state.settings, providers="local")
    await record.round(app, lambda: False)
    assert writer == []
    await record.round(app, lambda: True)
    [s] = await rows(app, "SELECT * FROM conversation_summary")
    assert [(t["topic"], t["start"], t["end"]) for t in s["topics"]] == [
        ("where the lanternwort grows", ZERO.isoformat(), (ZERO + timedelta(seconds=90)).isoformat()), ("watering it", (ZERO + timedelta(seconds=90)).isoformat(), (ZERO + timedelta(seconds=120)).isoformat())]
    assert s["follow_ups"] == ["look for the blue one"] and s["summary_text"].startswith("They asked") and s["mood_tone"] is None        # its own switch is off
    assert "TONE" not in writer[0][0]["content"] and "00:00 Person: Where does the lanternwort grow?" in writer[0][1]["content"]
    await record.round(app, lambda: True)
    assert len(writer) == 1


def test_a_tone_is_one_of_ours_and_nothing_on_health():
    made = summary.read(WRITTEN, ZERO, ZERO + timedelta(minutes=3), tone=True)
    assert made["mood_tone"] == "curious, calm"


async def test_a_model_that_is_away_is_asked_three_times_and_no_more(running, monkeypatch):  # noqa: F811
    app, _http = running
    await _talk(app, [1000, 1000, 1000])
    app.state.settings = dataclasses.replace(app.state.settings, providers="local")
    asked = []

    class Away:
        def __init__(self, _settings) -> None: ...

        async def complete(self, *_a, **_kw):
            asked.append(1)
            raise summary.ModelFailed("unreachable")
    monkeypatch.setattr(summary, "LocalModel", Away)
    for _ in range(5):
        await record.round(app)
    [s] = await rows(app, "SELECT * FROM conversation_summary")
    assert len(asked) == summary.TRIES and s["words_at"] is None and s["turns_user"] == 3        # the numbers are there all the same


def test_a_long_conversation_keeps_its_beginning_and_its_end():
    said = [{"speaker": "user", "text": f"{n} " + "word " * 50, "created_at": ZERO + timedelta(seconds=n)} for n in range(200)]
    told = summary.told(said)
    assert len(told) < summary.ALL_CHARS + 300 and told.startswith("00:00 Person: 0 ") and "03:19 Person: 199 " in told

