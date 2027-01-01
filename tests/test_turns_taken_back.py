"""A first half whose answer was not heard yet: what it did is not done a second time (VOX-TRN-002, VOX-TLS-003).

Real: the engine, its rules, tools and stores in a throwaway schema, and in the last test the voice client too. Faked: the reply model,
the microphone, the recognizer and the voice."""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.local.turns import background
from app.local.turns.background import Handover
from app.local.turns.client_sessions import client_sessions
from app.local.voice.host import VoiceConfig
from tests import test_client_turns as engine_side
from tests.test_client_turns import REMIND, rows, said, say, until
from tests.voice.unit.fakes import PauseSpeech
from tests.voice_client.fake_engine import TOKEN
from tests.voice_client.test_answers_and_halves import Speaking
from tests.voice_client.test_client_host import client_host, converse, spoken

model, running = engine_side.model, engine_side.running         # fixtures
TIMER = "set a timer for ten minutes"


async def take_back(http, turn: str) -> bool:
    res = await http.post(f"/v1/voice/turns/{turn}/take-back")
    assert res.status_code == 200, res.text
    return res.json()["takenBack"]


async def timers(app) -> list[tuple]:
    return await rows(app, "SELECT status FROM reminders WHERE kind = 'timer'")


async def test_a_timer_that_was_started_stands_however_early_the_rest_comes(running):
    app, http = running
    turn = str(uuid.uuid4())
    first = asyncio.create_task(say(http, TIMER, turnId=turn))
    await until(lambda: asyncio.sleep(0, _begun(app, turn)))
    assert await take_back(http, turn) is False                 # asked while it is being started
    answer = await first
    assert said(answer) == "Ten minute timer, starting now." and await take_back(http, turn) is False
    await say(http, "and thirty seconds", answer["sessionId"])
    assert len(await timers(app)) == 1


def _begun(app, turn: str) -> bool:
    return any(s.turn is not None and s.turn.turn_id == turn for s in client_sessions(app)._open.values())


async def test_a_timer_that_was_cancelled_stays_cancelled_and_says_so(running):
    app, http = running
    first = await say(http, TIMER)
    cancelled = await say(http, "cancel the timer", first["sessionId"])
    assert "cancelled" in said(cancelled) and await take_back(http, cancelled["turnId"]) is False
    assert await timers(app) == [("cancelled",)]


async def test_a_yes_is_taken_once(running):
    app, http = running
    asked = await say(http, REMIND)
    assert await take_back(http, asked["turnId"]) is False      # the read-back waits for its yes
    yes = await say(http, "yes", asked["sessionId"])
    assert said(yes) == "Reminder set." and await take_back(http, yes["turnId"]) is False
    await say(http, "but at six", asked["sessionId"])
    assert len(await rows(app, "SELECT id FROM reminders WHERE kind = 'reminder' AND status = 'pending'")) == 1


async def test_words_that_end_a_read_back_stand_too(running):
    _app, http = running
    asked = await say(http, REMIND)
    other = await say(http, "tell me about lamps", asked["sessionId"])
    assert await take_back(http, other["turnId"]) is False


async def test_work_that_was_begun_stands_and_is_told_before_the_first_words(running, monkeypatch):
    app, http = running
    begun = []

    async def hand_over(*_a, **_kw):
        begun.append(1)
        return Handover(run_id="run-1")

    monkeypatch.setattr(background, "hand_over", hand_over)
    turn = str(uuid.uuid4())
    res = await http.post("/v1/voice/turns", json={"text": "search the web for standing desks", "turnId": turn}, headers=engine_side.STREAM)
    events = [line.removeprefix("event: ") for line in res.text.splitlines() if line.startswith("event: ")]
    assert events[0] == "run" and events[-1] == "done" and '{"runId": "run-1"}' in res.text
    assert await take_back(http, turn) is False and begun == [1]


async def test_plain_talk_is_taken_back_while_it_is_answered_and_after(running, model):
    app, http = running
    model.reply, model.hold = ["Lisbon is nice.", "It has hills."], asyncio.Event()
    before = await say_all(http, model, "tell me about lamps")
    turn = str(uuid.uuid4())
    model.hold.clear()
    half = asyncio.create_task(say(http, "I would like to know", before["sessionId"], turnId=turn))
    await until(lambda: asyncio.sleep(0, len(model.asked) == 2))
    assert await take_back(http, turn) is True and model.stopped == 1
    await half
    model.hold.set()
    whole = await say(http, "I would like to know how far away the moon is", before["sessionId"])
    asked = model.asked[-1]
    assert not any("I would like to know" in m["content"] for m in asked["history"]) and "interrupted" not in (asked["note"] or "")
    assert await take_back(http, whole["turnId"]) is True       # said to its end, and nobody has heard it
    await until(lambda: _left_out(app, turn))
    assert await take_back(http, before["turnId"]) is False     # not the last turn any more
    assert await take_back(http, str(uuid.uuid4())) is False


@pytest.mark.parametrize("text, taken", [("I would like to know", True), (TIMER, False)])
async def test_the_question_may_be_there_before_the_turn(running, model, text, taken):
    """They come on two connections, and the first turn of a conversation has to open it first."""
    app, http = running
    model.reply, model.hold = ["Lisbon is nice.", "It has hills."], asyncio.Event()
    turn = str(uuid.uuid4())
    asked = asyncio.create_task(take_back(http, turn))
    await asyncio.sleep(0.1)
    assert not asked.done()
    await say(http, text, turnId=turn)
    assert await asked is taken and len(await timers(app)) == (0 if taken else 1)


async def say_all(http, model, text: str) -> dict:
    model.hold.set()
    return await say(http, text)


async def _left_out(app, turn: str) -> bool:
    return await rows(app, "SELECT left_out FROM turns WHERE id = %s", (turn,)) == [(True,)]


async def test_the_clock_can_be_asked_again_with_its_place(running):
    _app, http = running
    assert await take_back(http, (await say(http, "what time is it"))["turnId"]) is True


@pytest.mark.parametrize("first, rest, asked", [(TIMER, "and thirty seconds please", False), ("I would like to know", "how far away the moon is", True)])
async def test_a_whole_conversation_in_two_halves(running, model, first, rest, asked):
    """The person goes on before the answer has a sound: one timer and its announcement, and one question."""
    app, _ = running
    model.reply, model.first_token_s = ["Far away."], 0.3
    async with engine_side.served(app) as http:
        served = SimpleNamespace(address=engine_side_address(http))
        host, ports, capture, _ = client_host(served, [first, rest], config=VoiceConfig(conv_idle_s=3.0), speech=PauseSpeech())
        ports.recognizer.closed = False
        ports.recognizer.confirm_words = lambda _pcm: [SimpleNamespace(word=w) for w in rest.split()]
        reply = ports.delegate.reply

        async def answered(*a, **kw):
            ports.recognizer.closed = True
            return await reply(*a, **kw)

        ports.delegate.reply = answered
        await converse(host, Speaking(capture, ports.recognizer, 1, 30))
    heard = [r[0] for r in await rows(app, "SELECT user_text FROM turns ORDER BY started_at")]
    if asked:
        assert heard == [first, f"{first} {rest}"] and "Far away." in spoken(ports)
    else:
        assert heard == [first, rest] and "Ten minute timer, starting now." in spoken(ports) and len(await timers(app)) == 1


def engine_side_address(http):
    from app.local.voice_client.link import EngineAddress

    return EngineAddress(str(http.base_url).rstrip("/"), TOKEN)
