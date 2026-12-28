"""A turn of a voice client that becomes a run, through the real route (VOX-AGT-001, VOX-RPL-013)."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.local.agents import records as r
from app.local.agents import turns
from app.local.voice.delegate_lane import CANCELLED_PHRASE, DELEGATING_PHRASE

SPLIT = "work out 18 percent of 240 and split it three ways"


@pytest.fixture
async def say(eng):
    pytest.importorskip("mcp")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=eng.app), base_url="http://test") as client:
        async def send(text: str, session: str | None = None) -> dict:
            res = await client.post("/v1/voice/turns", json={"text": text, **({"sessionId": session} if session else {})})
            assert res.status_code == 200, res.text
            return res.json()
        yield send


def _words(answer: dict) -> list[str]:
    return [x["text"] for x in answer["sentences"]]


async def test_a_turn_becomes_a_run_and_the_result_is_asked_for(eng, say):
    await eng.store.set_enabled(True)
    first = await say(SPLIT)
    assert _words(first) == [DELEGATING_PHRASE] and first["route"] == "delegate"
    run_id = first["runId"]
    await asyncio.wait_for(eng.lane.settle(), 30)
    run = await eng.store.run(run_id)
    assert (run.state, run.origin_kind, run.session_id) == (r.FINISHED, "turn", first["sessionId"])
    found = await say("what did you find?", first["sessionId"])
    assert _words(found) == [f"You asked: {SPLIT}.", "That's 43.2.", "Split 3 ways, that's 14.4."]
    assert (await eng.store.run(run_id)).state == r.DELIVERED


async def test_cancel_that_ends_the_run(eng, say):
    await eng.store.set_enabled(True)
    await eng.store.set_agent_state("coordinator", r.AGENT_PAUSED)
    first = await say(SPLIT)
    assert _words(await say("cancel that", first["sessionId"])) == [CANCELLED_PHRASE]
    assert (await eng.store.run(first["runId"])).state == r.CANCELLED


async def test_with_runs_off_no_turn_starts_one(eng, say, monkeypatch):
    async def words(*_a, **_k):
        yield "I can talk about that."

    monkeypatch.setattr("app.local.llm_adapter.stream_reply", words)
    answer = await say(SPLIT)
    assert _words(answer) == ["I can talk about that."] and answer.get("runId") is None
    assert await eng.store.runs() == []


async def test_a_turn_that_starts_no_run_wakes_nothing(eng, say, monkeypatch):
    """With runs on: no role's model, no tool server, no run (VOX-AGT-001 item 4)."""
    async def words(*_a, **_k):
        yield "I am well."

    monkeypatch.setattr("app.local.llm_adapter.stream_reply", words)
    await eng.store.set_enabled(True)
    model = eng.model("never said")
    assert _words(await say("how are you")) == ["I am well."]
    assert model.prompts == [] and eng.lane._workers == {} and await eng.store.runs() == []
    assert getattr(eng.app.state, "connectors", None) is None or not eng.app.state.connectors.states("calculator")


async def test_the_reply_models_wording_adds_no_change(eng):
    await eng.store.set_enabled(True)
    await eng.store.set_agent_state("coordinator", r.AGENT_PAUSED)
    async with eng.app.state.store.pool.connection() as conn:
        await conn.execute("INSERT INTO settings (key, value) VALUES ('privacyMode', '{\"value\": \"connectors\"}')"
                           " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value")
        await conn.commit()
    taken = await turns.hand_over(eng.app, "archive every mail", said="which mails came today", session_id=None, turn_id=None)
    assert (await eng.store.run(taken.run_id)).request == "which mails came today"
