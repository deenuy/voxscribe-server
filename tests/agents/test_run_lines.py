"""What a voice client is given to say about background work of its conversation (VOX-AGT-010): POST /v1/runs/{id}/line."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.local.agents import delivery
from app.local.agents import records as r
from app.local.turns.background import Handover
from app.local.turns.client_sessions import RUN_ANSWER_S, client_sessions
from tests.agents.test_run_approvals import _waiting


@pytest.fixture
async def http(eng, monkeypatch):
    async def words(*_a, **_k):
        yield "I can talk about that."

    monkeypatch.setattr("app.local.llm_adapter.stream_reply", words)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=eng.app), base_url="http://test") as client:
        yield client


async def _conversation(http) -> str:
    return (await http.post("/v1/voice/turns", json={"text": "tell me about lamps"})).json()["sessionId"]


async def _line(http, run, **params) -> str:
    res = await http.post(f"/v1/runs/{run.id}/line", params=params)
    assert res.status_code == 200, res.text
    return " ".join(s["text"] for s in res.json()["sentences"])


async def _finished(eng, session: str | None):
    run = await eng.store.create_run("what do my books say about rest", origin_kind="turn", session_id=session)
    await eng.store.move_run(run.id, r.RUNNING)
    return await eng.store.move_run(run.id, r.FINISHED, result="Rest is part of the work.")


async def test_the_answer_is_given_once_to_the_conversation_that_asked_and_is_part_of_it(eng, http):
    await eng.store.set_enabled(True)
    session = await _conversation(http)
    run = await _finished(eng, session)
    said = await _line(http, run)
    assert said == "You asked: what do my books say about rest. Rest is part of the work."
    assert await _line(http, run) == "" and (await eng.store.run(run.id)).state == r.DELIVERED
    open_one = client_sessions(eng.app)._open[session]
    assert open_one.context.history[-1] == {"role": "assistant", "content": said} and not open_one.idle.cancelled()
    assert (await http.get(f"/v1/runs/{run.id}/result")).json()["alreadyDelivered"] is True


async def test_nothing_is_given_to_a_conversation_that_is_over_or_that_was_never_a_clients(eng, http):
    await eng.store.set_enabled(True)
    session = await _conversation(http)
    of_it, of_none = await _finished(eng, session), await _finished(eng, None)
    client_sessions(eng.app)._end(client_sessions(eng.app)._open[session], "test")
    assert await _line(http, of_it) == await _line(http, of_none) == ""
    assert (await eng.store.run(of_it.id)).delivered_at is None             # the app still shows it as new
    assert (await http.post("/v1/runs/6f0c5c1e-3f0e-4a86-9d5e-0b8a4f7f1c12/line")).status_code == 404


async def test_a_run_that_failed_or_takes_long_says_so_and_one_at_work_says_nothing_yet(eng, http):
    await eng.store.set_enabled(True)
    session = await _conversation(http)
    run = await eng.store.create_run("what do my books say about rest", origin_kind="turn", session_id=session)
    await eng.store.move_run(run.id, r.RUNNING)
    assert await _line(http, run) == "" and await _line(http, run, late="true") == delivery.LATE_LINE
    await eng.store.move_run(run.id, r.FAILED, error_code="engine_error")
    assert await _line(http, run) == delivery.ENDED_LINES[r.FAILED] and await _line(http, run) == ""


async def test_a_change_that_waits_for_a_yes_is_announced_without_its_words(eng, http):
    session = await _conversation(http)
    run, _ = await _waiting(eng)
    async with eng.app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE agent_runs SET session_id = %s WHERE id = %s", (session, run.id))
        await conn.commit()
    assert await _line(http, run) == delivery.CHANGE_WAITS and (await eng.store.run(run.id)).state == r.WAITING_APPROVAL


async def test_quiet_hours_hold_and_the_conversation_is_kept_open_for_the_answer(eng, http, monkeypatch):
    await eng.store.set_enabled(True)
    session = await _conversation(http)
    run = await _finished(eng, session)
    monkeypatch.setattr(delivery, "_quiet_hours", lambda _app, _now: True)
    assert await _line(http, run) == "" and (await eng.store.run(run.id)).delivered_at is None
    sessions = client_sessions(eng.app)
    kept = sessions._open[session]
    kept.delegate.handed = Handover(run_id=run.id)
    kept.idle.cancel()
    sessions._wait_for_next(kept)
    assert kept.idle.when() - asyncio.get_running_loop().time() > RUN_ANSWER_S - 5
