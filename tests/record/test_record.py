"""The record of a conversation is written while it goes on, and says how it ended (app/local/record/, migration 086)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid

import httpx
import pytest

from app.local import forget_conversation, record
from app.local.config import Config
from app.local.record import keeper, setup
from tests import test_client_turns
from tests.conftest import make_app
from tests.test_client_turns import say
from tests.testdb import TEST_DATABASE_URL, schema_url

model = test_client_turns.model         # a fixture, shared

CLIENT = {"app": "voice-client", "version": "1.2.3", "commit": "abc1234", "computer": "macbook", "testRun": "run-7", "travelMode": True,
          "models": {"speechToText": "small.en", "textToSpeech": "caramel-2", "turnDetector": "silero 5", "wakeWord": "kws 3.3M"}}


@contextlib.asynccontextmanager
async def engine(schema: str, **settings):
    app = await make_app(schema, settings=Config(database_url=TEST_DATABASE_URL, providers="fake", **{"conversation_record": True, **settings}))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            yield app, http


@pytest.fixture
async def running(throwaway_schema, model):
    async with engine(throwaway_schema) as (app, http):
        yield app, http


async def rows(app, sql: str, *params) -> list[dict]:
    if getattr(app.state, "record", None) is not None:
        await app.state.record.settle()
    async with app.state.store.pool.connection() as conn:
        cur = await conn.execute(sql, params)
        found = await cur.fetchall() if cur.description else []
        await conn.commit()
        return [dict(zip((c.name for c in cur.description), r, strict=True)) for r in found] if cur.description else []


async def typed(http, question: str, thread: str | None = None, **more) -> dict:
    res = await http.post("/v1/ask", json={"question": question, **({"threadId": thread} if thread else {}), **more})
    assert res.status_code == 200, res.text
    return [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")][-1]


# ── while it goes on ─────────────────────────────────────────────────────────


async def test_a_spoken_conversation_from_its_first_word_to_its_end(running, model):
    app, http = running
    first = await say(http, "How are you?", client=CLIENT, sure=0.93)
    [head] = await rows(app, "SELECT * FROM conversations")
    assert (head["id"], head["mode"], head["end_reason"], head["ended_at"]) == (first["sessionId"], "voice", None, None)        # it is there, and it goes on
    assert (head["app"], head["app_version"], head["commit_sha"], head["device"], head["test_run_id"], head["travel_mode"]) == ("voice-client", "1.2.3", "abc1234", "macbook", "run-7", True)
    assert head["models"]["speechToText"] == {"name": "small.en"} and head["models"]["reply"]["name"] and head["models"]["wakeWord"] == {"name": "kws 3.3M"}
    assert head["engine_version"] and head["persona_version"] and head["prompt_version"] and len(head["config_hash"]) == 16
    await say(http, "What is 18 percent of 240?", first["sessionId"])
    await http.post(f"/v1/voice/turns/{first['turnId']}/heard", json={"clauses": 9, "pauseMs": 700, "writtenMs": 210, "soundMs": 900})
    last = await say(http, "goodbye", first["sessionId"])
    await app.state.client_sessions.settle()
    [head] = await rows(app, "SELECT * FROM conversations")
    assert head["end_reason"] == "user_closed" and head["duration_s"] >= 0
    said = await rows(app, "SELECT * FROM conversation_messages ORDER BY seq")
    assert [(m["seq"], m["speaker"]) for m in said] == [(n, "user" if n % 2 else "vox") for n in range(1, 7)]
    assert said[0]["turn_id"] == said[1]["turn_id"] == first["turnId"] and said[5]["turn_id"] == last["turnId"]
    opening, answer = said[:2]
    assert (opening["text"], opening["asr_text"], opening["state"]) == ("How are you?", "How are you?", "complete") and abs(opening["asr_confidence"] - 0.93) < 0.001
    assert (answer["route"], answer["route_reason"], answer["pause_ms"], answer["user_end_to_asr_ms"], answer["total_latency_ms"]) == ("llm", "no_rule", 700, 210, 1600)
    assert answer["first_sentence_ms"] is not None and answer["trace_id"] == first["turnId"].replace("-", "")
    assert {m["route"] for m in said if m["speaker"] == "vox"} == {"llm", "calculator", "closing"}
    [told] = await rows(app, "SELECT * FROM conversation_summary")          # its numbers are there at once
    assert (told["turns_user"], told["turns_vox"], told["latency_p50_ms"] is not None, told["errors"], told["words_at"]) == (3, 3, True, 0, None)


async def test_it_ends_by_silence_and_after_an_answer_that_failed_by_the_engine(running, model, monkeypatch):
    app, http = running
    quiet = await say(http, "How are you?")
    sessions = app.state.client_sessions
    sessions._end(sessions._open[quiet["sessionId"]], "idle")
    broken = await say(http, "And how are you now?")
    await rows(app, "SELECT 1")
    await rows(app, "UPDATE turn_records SET state = 'failed' WHERE ref = %s", broken["sessionId"])
    sessions._end(sessions._open[broken["sessionId"]], "idle")
    await sessions.settle()
    found = {r["id"]: r["end_reason"] for r in await rows(app, "SELECT id, end_reason FROM conversations")}
    assert found == {quiet["sessionId"]: "timeout", broken["sessionId"]: "engine_error"}


async def test_a_typed_conversation_is_over_after_half_an_hour_and_goes_on_with_the_next_question(running):
    app, http = running
    done = await typed(http, "What time is it?", client=CLIENT)
    [head] = await rows(app, "SELECT * FROM conversations")
    assert (head["id"], head["mode"], head["device"], head["end_reason"]) == (done["threadId"], "chat", "macbook", None)
    [turn] = await rows(app, "SELECT * FROM turn_records")
    assert (turn["turn_id"], turn["state"]) == (done["id"], "complete") and turn["first_ms"] is not None
    assert await record.close_quiet(app) == 0
    await rows(app, "UPDATE conversation_records SET last_at = now() - interval '31 minutes'")
    assert await record.close_quiet(app) == 1
    [head] = await rows(app, "SELECT * FROM conversations")
    assert head["end_reason"] == "timeout" and head["ended_at"] is not None
    await typed(http, "What day is it?", done["threadId"])
    [head] = await rows(app, "SELECT * FROM conversations")
    assert head["end_reason"] is None and len(await rows(app, "SELECT 1 FROM turn_records")) == 2


async def test_the_record_holds_no_word_and_slows_no_turn(running, model):
    app, http = running
    began = time.perf_counter()
    for _ in range(200):
        app.state.record.turn("voice", "s", str(uuid.uuid4()))
    each_us = (time.perf_counter() - began) / 200 * 1e6
    assert each_us < 1000, f"{each_us:.0f} us for each thing that is told"       # the rule of the traces: at most a millisecond
    await say(http, "Where does the lanternwort grow?")
    for table in ("conversation_records", "turn_records"):
        assert await rows(app, f"SELECT 1 FROM {table} t WHERE t::text ILIKE '%%lanternwort%%'") == []


# ── how it ended when nobody could say so ────────────────────────────────────


@contextlib.contextmanager
def _a_model_that_never_answers():
    """A model server that takes a question and says nothing."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield f"http://127.0.0.1:{server.getsockname()[1]}"


async def _until(condition, seconds: float = 30):
    end = time.monotonic() + seconds
    while not (found := await condition()):
        assert time.monotonic() < end, "it did not happen in time"
        await asyncio.sleep(0.05)
    return found


@pytest.mark.parametrize("how, by", [("crash", signal.SIGKILL), ("engine_stopped", signal.SIGTERM)])
async def test_an_engine_that_goes_in_the_middle_of_a_turn(throwaway_schema, tmp_path, how, by):
    """A real engine, killed while it answers: the conversation and the words are there, its last turn is unfinished, and the next engine does not call
    it a normal end."""
    with _a_model_that_never_answers() as host:
        proc = subprocess.Popen([sys.executable, "-m", "app.local.engine", "--port", "0", "--providers", "fake", "--no-auth", "--database-url", schema_url(throwaway_schema)],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                env={**os.environ, "VOXSCRIBE_CONVERSATION_RECORD": "on", "VOXSCRIBE_OLLAMA_HOST": host, "VOXSCRIBE_DATA_DIR": str(tmp_path)})
        try:
            line = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), 60)
            port = json.loads(line)["port"]
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=60) as http:
                asked = asyncio.create_task(http.post("/v1/voice/turns", json={"text": "How are you today?"}))
                import psycopg

                async def open_turn():
                    async with await psycopg.AsyncConnection.connect(TEST_DATABASE_URL, options=f"-c search_path={throwaway_schema},public") as conn:
                        return await (await conn.execute("SELECT t.user_text, r.state, r.route FROM turns t JOIN turn_records r ON r.turn_id = t.id")).fetchone()
                assert await _until(open_turn) == ("How are you today?", "open", None)        # saved as it happens
                proc.send_signal(by)
                await asyncio.to_thread(proc.wait, 30)
                await asyncio.gather(asked, return_exceptions=True)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    async with engine(throwaway_schema, data_dir=str(tmp_path)) as (app, _http):
        [head] = await rows(app, "SELECT mode, end_reason, ended_at FROM conversations")
        [turn] = await rows(app, "SELECT text, state FROM conversation_messages WHERE speaker = 'user'")
        assert await record.round(app) >= 1 and len(await rows(app, "SELECT 1 FROM conversation_summary")) == 1          # also after a crash
        assert turn["text"] == "How are you today?" and head["ended_at"] is not None
        if by is signal.SIGKILL:
            assert turn["state"] == "unfinished"
        assert head["end_reason"] == how


async def test_the_client_says_that_the_person_pressed_end(running, model):
    app, http = running
    for how, late in (("user_closed", False), ("user_closed", True), ("timeout", False)):
        talk = (await say(http, "How are you?"))["sessionId"]
        if late:                                    # the engine saw first that nothing more came
            app.state.client_sessions._end(app.state.client_sessions._open[talk], "idle")
            await app.state.client_sessions.settle()
        assert (await http.post(f"/v1/voice/sessions/{talk}/over", json={"how": how})).json() == {"kept": True}
        assert (await rows(app, "SELECT end_reason FROM conversations WHERE id = %s", talk))[0]["end_reason"] == how
    assert (await http.post(f"/v1/voice/sessions/{uuid.uuid4()}/over", json={"how": "crash"})).status_code == 400


async def test_a_tool_a_fact_and_what_went_out_name_the_question_that_caused_them(running):
    """Ask kept its tools and the memory its changes without saying for which question."""
    from app.local import cause
    from app.local.memory_store.voice import remember
    from app.local.tools.runtime import CallContext
    from app.local.tools.runtime import call as call_tool

    app, http = running
    asked = await typed(http, "What time is it?")
    with cause.because(cause.ASK, asked["id"]):
        kept = await call_tool(app, "memory.remember", {"what": "the lantern on the porch is green"}, CallContext(None, None), lambda args: remember(app, args))
    assert kept.executed
    [tool] = await rows(app, "SELECT * FROM conversation_tools WHERE tool_name = 'memory.remember'")
    assert (tool["turn_id"], tool["conversation_id"], tool["mode"]) == (asked["id"], asked["threadId"], "chat")
    [change] = [m for m in await rows(app, "SELECT * FROM memory_changes") if m["action"] == "add"]
    assert (change["turn_id"], change["fact_text"]) == (asked["id"], "The lantern on the porch is green")


# ── whose, and when it goes ──────────────────────────────────────────────────


async def test_it_goes_with_its_conversation_and_with_the_switch(running, throwaway_schema, model):
    app, http = running
    spoken, written = await say(http, "How are you?"), await typed(http, "What time is it?")
    await rows(app, "SELECT 1")
    assert await forget_conversation.delete(app, meeting=spoken["sessionId"])
    assert [r["kind"] for r in await rows(app, "SELECT kind FROM conversation_records")] == ["chat"] == [r["kind"] for r in await rows(app, "SELECT kind FROM turn_records")]
    await forget_conversation.delete(app, thread=written["threadId"])
    assert await rows(app, "SELECT 1 FROM conversation_records") == [] and await rows(app, "SELECT 1 FROM turn_records") == []


async def test_switched_off_and_in_senior_care_there_is_none(throwaway_schema, model):
    for settings in ({"conversation_record": False}, {"voice_mode": "seniorcare"}):
        async with engine(throwaway_schema, **settings) as (app, http):
            assert isinstance(record.recorder(app), keeper.NoRecorder)
            await http.post("/v1/voice/turns", json={"text": "How are you?", "client": CLIENT, "sure": 0.5})
            assert await rows(app, "SELECT 1 FROM conversation_records") == []


def test_the_digest_of_the_settings_follows_them_and_holds_no_secret():
    plain = Config(providers="fake")
    assert setup.settings_hash(plain) == setup.settings_hash(Config(providers="fake"))
    assert setup.settings_hash(plain) != setup.settings_hash(Config(providers="fake", warmth=True)) != setup.settings_hash(Config(providers="fake", voice_reply_model="other"))
    for private in ({"vox_user_name": "Ada"}, {"vox_location": "Port Ellen"}, {"ntfy_topic": "t"}, {"google_maps_key": "k"}, {"database_url": "postgresql://a:b@c/d"}, {"data_dir": "/x"}):
        assert setup.settings_hash(plain) == setup.settings_hash(Config(providers="fake", **private)), private
