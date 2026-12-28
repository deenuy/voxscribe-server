"""The voice suite catches what it is there for (PL87): an answer lost late in a conversation, and an engine whose
reply model is not there. The engine is the real one, in process, with a scripted reply model."""
from __future__ import annotations

import argparse
import dataclasses
import json

import httpx
import pytest

from app.local import runtime_status as rt
from evals.voice import __main__ as command
from evals.voice import suite
from tests.test_client_turns import engine, model  # noqa: F401 - fixture
from tests.testdb import TEST_DATABASE_URL  # noqa: F401 - refuses an unsafe database on import

LIMITS = json.loads(suite.THRESHOLDS.read_text())["voice"]
FRANCE = {"say": "What is the capital of France?", "route": "llm", "says": "paris"}


def heard(*texts, route="llm", decision="pass", category="ok", **kw):
    return suite.Heard(route, tuple({"text": t, "decision": decision, "category": category} for t in texts), "s", 100, **kw)


@pytest.mark.parametrize(("answer", "outcome", "why"), [
    (heard("It's Paris."), "right", ""),
    (heard("I'm sorry, I didn't catch that. Could you say it again?", decision="replace", category="no_reply"), "lost", "no_reply"),
    (heard("Hmm, I didn't quite catch that."), "lost", "said_not_caught"),
    (heard(), "lost", "nothing_said"),
    (heard(error="http_500"), "lost", "http_500"),
    (heard("I'm looking that up, it'll take a moment.", route="delegate"), "wrong_route", ""),
    (heard("It's a lovely country."), "not_right", "expected_words_missing"),
])
def test_what_a_turn_came_to(answer, outcome, why):
    judged = suite.judge("voice-001", 3, FRANCE, answer)
    assert (judged.outcome, judged.why) == (outcome, why)


def test_a_reminder_line_that_was_owed_is_not_the_answer():
    judged = suite.judge("voice-001", 1, FRANCE, heard("Paris.", "Earlier, your ten minute timer ended."))
    assert (judged.outcome, judged.owed, judged.answer) == ("right", 1, "Paris.")
    assert suite.judge("voice-001", 1, FRANCE, heard("Earlier, your ten minute timer ended.")).outcome == "lost"


def test_a_holiday_on_another_day_is_not_right():
    from datetime import date

    small_talk, answer = {"say": "Hey Vox, how are you?", "route": "llm"}, heard("Great! It's 12:17 am, Christmas Day!")
    assert suite.judge("v", 1, small_talk, answer, today=date(2026, 12, 28)).why == "a_day_that_is_not_today"
    assert suite.judge("v", 1, small_talk, answer, today=date(2026, 12, 25)).outcome == "right"
    asked = {"say": "When is Christmas Day?", "route": "llm"}
    assert suite.judge("v", 1, asked, heard("Christmas Day is on Friday."), today=date(2026, 12, 28)).outcome == "right"


def test_one_lost_answer_in_a_full_run_misses_the_thresholds():
    right = suite.judge("voice-001", 1, FRANCE, heard("Paris."))
    lost = suite.judge("voice-001", 3, FRANCE, heard())
    assert suite.missed(suite.scores([right] * 60), LIMITS, times_count=True) == []
    found = suite.missed(suite.scores([right] * 99 + [lost]), LIMITS, times_count=True)
    assert found == ["99.0 percent answered, at least 100 is needed", "1 answers lost, at most 0 allowed"]
    assert suite.missed(suite.scores([right] * 59), LIMITS, times_count=True) != []
    assert suite.missed(suite.scores([]), LIMITS, times_count=True) != []


def test_a_slow_first_sentence_counts_only_on_the_engines_machine():
    slow = dataclasses.replace(suite.judge("voice-001", 1, FRANCE, heard("Paris.")), first_ms=2000)
    found = suite.scores([slow] * 60)
    assert len(suite.missed(found, LIMITS, times_count=True)) == 1
    assert suite.missed(found, LIMITS, times_count=False) == []
    assert command.on_the_engines_machine("http://127.0.0.1:8000") and command.on_the_engines_machine("http://localhost:1")
    assert not command.on_the_engines_machine("http://192.0.2.7:8000")


def test_the_conversations_are_enough_and_well_formed():
    held = suite.conversations()
    assert len({c["id"] for c in held}) == len(held)
    assert all(3 <= len(c["turns"]) <= 8 for c in held)
    turns = [t for c in held for t in c["turns"]]
    assert len(turns) >= 60 and all(set(t) <= {"say", "route", "says", "never"} for t in turns)
    # the fault that no unit test saw: a plain question, later than the second turn, in many conversations
    assert sum(t["say"] == FRANCE["say"] for c in held for t in c["turns"][2:]) >= 10


# ── against the engine ───────────────────────────────────────────────────────


def options(**kw) -> argparse.Namespace:
    return argparse.Namespace(**{"repeat": 1, "only": ["voice-001"], "show": False, "out": None, "reminders_heard": False, **kw})


FACTS = {"Italy": "Rome.", "leap": "366.", "France": "Paris."}


@pytest.fixture
def knows(model, monkeypatch):  # noqa: F811
    """The scripted model answers the first conversation; `knows.lost` is a question it says nothing to."""
    from app.local import llm_adapter

    model.lost = None

    async def stream(user_text, **kw):
        lost = model.lost and model.lost in user_text
        model.reply = [] if lost else [next((a for k, a in FACTS.items() if k in user_text), "That's nice.")]
        async for token in model.stream(user_text, **kw):
            yield token

    monkeypatch.setattr(llm_adapter, "stream_reply", stream)
    return model


async def test_an_answer_lost_at_the_third_turn_is_found(throwaway_schema, knows, capsys, tmp_path):
    async with engine(throwaway_schema) as (app, http):
        out = tmp_path / "result.json"
        await command.run(http, "http://127.0.0.1:1", options(out=out))
        assert [t["outcome"] for t in json.loads(out.read_text())["turns"]] == ["right"] * 6
        knows.lost = "France"
        assert await command.run(http, "http://127.0.0.1:1", options()) == 1
        printed = capsys.readouterr().out
        assert "lost        voice-001 turn 3 [llm] What is the capital of France? (no_reply)" in printed
        assert "NOT PASSED" in printed
        async with app.state.store.pool.connection() as conn:       # nothing is left in the person's library
            assert (await (await conn.execute("SELECT count(*) FROM meetings")).fetchone())[0] == 0


async def test_a_timer_that_was_left_running_is_cancelled(throwaway_schema, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(suite, "conversations", lambda: [
        {"id": "voice-001", "turns": [{"say": "Set a timer for thirty minutes", "route": "reminder"}]}])
    async with engine(throwaway_schema) as (_app, http):
        kept = (await http.post("/v1/voice/turns", json={"text": "set a timer for ten minutes"})).json()
        assert kept["route"] == "reminder"
        await command.run(http, "http://127.0.0.1:1", options())
        items = (await http.get("/v1/reminders")).json()["items"]
        assert sorted(i["state"] for i in items) == ["cancelled", "scheduled"]      # the person's own stays


@pytest.mark.parametrize(("installed", "words"), [
    (["gemma4:12b", "nomic-embed-text:latest"], "llama3.2, the model that answers in a conversation, is not installed"),
    (None, "The local model server on the engine's machine does not answer"),
])
async def test_a_missing_reply_model_is_named_before_anything_is_asked(throwaway_schema, model, monkeypatch, capsys,  # noqa: F811
                                                                       installed, words):
    async def probe(_host):
        return None if installed is None else {"loaded": [], "installed": [{"name": n} for n in installed]}

    async with engine(throwaway_schema) as (app, http):
        app.state.settings = dataclasses.replace(app.state.settings, providers="local")
        monkeypatch.setattr(rt, "probe_runtime", probe)
        assert await command.run(http, "http://127.0.0.1:1", options()) == 2
        assert words in capsys.readouterr().err
        assert model.asked == []


async def test_no_engine_and_no_token_are_said_plainly(authed_client, capsys):
    async with httpx.AsyncClient(base_url="http://127.0.0.1:1") as nobody:
        assert await command.run(nobody, "http://127.0.0.1:1", options()) == 2
    assert "does not answer at this address" in capsys.readouterr().err
    authed_client.headers.pop("Authorization")
    assert await command.run(authed_client, "http://127.0.0.1:1", options()) == 2
    assert "refused the token" in capsys.readouterr().err


async def test_the_labelling_sheet_leaves_the_verdict_to_a_person(throwaway_schema, knows, tmp_path):
    from evals.voice import labels

    async with engine(throwaway_schema) as (_app, http):
        async def forget(_meeting):
            return None

        judged = await suite.hold(http, suite.conversations()[4], forget)
    found = labels.rows(judged)
    assert [r[0] for r in found] == ["voice-005-turn-1", "voice-005-turn-3", "voice-005-turn-5"]    # not the clock's
    assert all(r[3:] == ("", "") for r in found) and "What time is it?" in found[1][1]
