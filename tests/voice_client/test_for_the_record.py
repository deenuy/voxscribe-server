"""What the client tells for the record of a conversation: what it is, how sure the words are, and how the conversation ended here."""
from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace

import pytest

from app.local import providers
from app.local.voice_client import told
from app.local.voice_client.link import EngineLink
from tests.voice_client.fake_engine import FakeEngine, says
from tests.voice_client.test_client_host import client_host, converse


async def _told(engine: FakeEngine):
    while not engine.over:
        await asyncio.sleep(0.01)
    return engine.over


async def test_what_it_is_goes_once_and_how_sure_the_words_are_with_each_turn():
    async with FakeEngine(says("Well."), says("Good.")) as engine:
        host, ports, capture, _ = client_host(engine, ["how are you", "very well today"])
        ports.delegate.client, ports.delegate.sure = {"app": "VoxScribe", "version": "1.2.3"}, lambda: 0.91
        await converse(host, capture)
        assert [(a.get("client"), a["sure"]) for a in engine.asked] == [({"app": "VoxScribe", "version": "1.2.3"}, 0.91), (None, 0.91)]
        assert await asyncio.wait_for(_told(engine), 5) == [("engine-session", "timeout")]           # nobody pressed anything


@pytest.mark.parametrize("by", ["end", "engine"])
async def test_end_is_told_and_what_the_engine_ended_itself_is_not(by):
    async with FakeEngine(says("Well.", end=by == "engine"), says("Good.")) as engine:
        host, ports, capture, _ = client_host(engine, ["how are you", "and then"])
        closed = ports.delegate.session_closed

        async def session_closed(session_id):
            if by == "end":
                host._open.request_stop()
            await closed(session_id)
        ports.delegate.session_closed = session_closed
        await converse(host, capture)
        if by == "end":
            assert await asyncio.wait_for(_told(engine), 5) == [("engine-session", "user_closed")]
        else:
            await asyncio.sleep(0.1)
            assert engine.over == []


async def test_an_engine_that_is_away_keeps_nobody_waiting():
    engine = FakeEngine()
    await engine.up()
    link = EngineLink(engine.address)
    assert await link.health([{"id": "1"}]) is True and engine.health == [{"id": "1"}]
    assert link.peer == ("127.0.0.1", engine.port)
    await engine.down()
    assert await link.health([{"id": "2"}]) is False
    await link.over("s", "user_closed")
    await link.close()


class _Model:
    """A stand-in for the recognizer's model: segments of these (seconds, log probability)."""

    def __init__(self, *segments) -> None:
        self.segments = segments

    def transcribe(self, _audio, **_kw):
        return (SimpleNamespace(text="word", start=0.0, end=s, avg_logprob=p, no_speech_prob=0.1, words=None) for s, p in self.segments), None


def test_how_sure_it_was_is_the_likelihood_of_its_words_by_length():
    provider = providers._NoSpeechWhisperProvider(model_size="tiny")
    provider._model = _Model((3.0, -0.1), (1.0, -0.5))
    provider.measure_no_speech(lambda: provider.transcribe([0.0] * 16_000, 16_000))
    assert provider.sure == round(math.exp(-0.2), 3)
    provider.measure_no_speech(lambda: None)                    # the words were written down before the pause: no new decode
    assert provider.sure == round(math.exp(-0.2), 3)


def test_it_tells_versions_and_no_name():
    found = told.of({"VOXSCRIBE_APP_VERSION": "2.0.0", "VOXSCRIBE_TEST_RUN": "run-3", "VOXSCRIBE_TEST_TRAVEL": "on"}, hears="a", speaks="b", wakes="c")
    assert (found["app"], found["version"], found["testRun"], found["travelMode"], found["computer"]) == ("VoxScribe", "2.0.0", "run-3", True, "macbook")
    from app.local.record.client import ClientInfo

    assert ClientInfo(**found).told()["models"] == {"speechToText": "a", "textToSpeech": "b", "turnDetector": "silero", "wakeWord": "c"}
    assert "testRun" not in told.of({}, hears="a", speaks="b", wakes="c") and told.of({}, hears="a", speaks="b", wakes="c")["app"] == "voice client"
