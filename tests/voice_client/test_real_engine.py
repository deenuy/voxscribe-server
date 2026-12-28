"""The voice client against the engine's own POST /v1/voice/turns (VOX-RPL-013, VOX-WAK-013).

Real: the engine with its sessions, rules, reminders, gate and stores in a throwaway schema, a
loopback connection, and the client's link, delegate, gate and host. Fakes: the reply model, the
microphone, the recognizer and the voice."""
from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest

from app.local.voice.host import VoiceConfig
from app.local.voice_client import link as link_mod
from app.local.voice_client.link import Began, Done, EngineAddress, EngineLink, Sentence
from tests import test_client_turns as engine_side

from .fake_engine import TOKEN
from .test_client_host import client_host, converse, spoken

pytestmark = pytest.mark.integration

model, running = engine_side.model, engine_side.running         # fixtures


class Served:
    """The real engine where the other tests have a fake one: it only needs an address."""

    def __init__(self, http) -> None:
        self.address = EngineAddress(str(http.base_url).rstrip("/"), TOKEN)


@pytest.fixture
async def engine(running):
    app, _ = running
    async with engine_side.served(app) as http:
        yield app, Served(http)


async def test_a_conversation_from_wake_to_farewell(engine, model):
    _app, served = engine
    model.reply = ["Pretty good today.", "How are you?"]
    host, ports, capture, _ = client_host(
        served, ["how are you", "what is eighteen percent of two hundred and forty", "goodbye",
                 "never heard"], config=VoiceConfig())
    await converse(host, capture)
    said = spoken(ports)
    assert said[:2] == ["Pretty good today.", "How are you?"]
    assert re.search(r"43\.2|forty-three", " ".join(said))       # a tool's answer, no model
    assert len(model.asked) == 1
    assert len(said) >= 4 and host.ports.delegate._session is None     # a farewell, and it is over


async def test_the_conversation_goes_on_after_an_interruption(engine, model):
    _app, served = engine
    model.reply, model.hold = ["The first.", "The second."], asyncio.Event()
    link = EngineLink(served.address)
    events = link.turn("tell me two things", turn_id="6f0c5c1e-3f0e-4a86-9d5e-0b8a4f7f1c11")
    began, look, first = await anext(events), await anext(events), await anext(events)
    assert look.look["route"] == "llm" and look.look["cards"] == []
    assert isinstance(began, Began) and first == Sentence("The first.", "pass")
    await events.aclose()                                         # the person spoke over it
    model.reply, model.hold = ["Sure."], None
    after = [e async for e in link.turn("something else", session_id=began.session_id)]
    assert after[0] == began and Sentence("Sure.", "pass") in after
    assert after[-1].session_id == began.session_id
    assert model.stopped == 1
    assert any(m["content"] == "tell me two things" for m in model.asked[-1]["history"])
    await link.close()


async def test_a_turn_sent_again_is_answered_and_not_run_twice(engine, model):
    _app, served = engine
    link = EngineLink(served.address)
    turn = "6f0c5c1e-3f0e-4a86-9d5e-0b8a4f7f1c12"
    once = [e async for e in link.turn("how are you", turn_id=turn)]
    again = [e async for e in link.turn("how are you", turn_id=turn,
                                        session_id=once[-1].session_id)]
    assert [e for e in again if isinstance(e, Sentence)] == [
        e for e in once if isinstance(e, Sentence)]
    assert len(model.asked) == 1
    await link.close()


async def test_a_control_comes_back_for_the_voice_to_do(engine, model):
    _app, served = engine
    link = EngineLink(served.address)
    events = [e async for e in link.turn("turn it up")]
    assert isinstance(events[-1], Done) and events[-1].route == "control.volume_up"
    assert not any(isinstance(e, Sentence) for e in events)
    await link.close()


async def test_a_timer_set_from_here_is_said_here(engine, model, monkeypatch):
    app, served = engine
    monkeypatch.setattr(link_mod, "CHECK_AGAIN_S", 0.05)
    now = [datetime.now(UTC)]
    app.state.clock = lambda: now[0]
    link = EngineLink(served.address)
    follow = link.events()
    heard = asyncio.ensure_future(anext(e async for e in follow if e[0] == "reminder.line"))
    await asyncio.sleep(0.3)
    said = [e async for e in link.turn("set a timer for one second")]
    assert any(isinstance(e, Sentence) for e in said)
    _kind, data = await asyncio.wait_for(heard, 15)
    now[0] += timedelta(seconds=2)
    line = await link.due_line(data["reminderId"])
    assert line and "timer" in line.lower()
    assert await link.due_line(data["reminderId"]) is None        # given once
    await follow.aclose()
    await link.close()
