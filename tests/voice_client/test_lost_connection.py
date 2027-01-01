"""The network between the voice client and the engine is gone for ten seconds, in the middle of a talk (app/local/voice_client/lost.py).

Real: the engine with its rules, reminders, sessions and gate in a throwaway schema, the connection, and the client's link, delegate, gate and
host. Fakes: the reply model, the microphone, the recognizer and the voice. Counted at the engine: one run, one search, one action."""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager

import pytest

from app.local.routers import voice_turns
from app.local.tools import web_search
from app.local.voice.clause_splitter import split_into_clauses
from app.local.voice.host import VoiceConfig
from app.local.voice_client import lost
from app.local.voice_client.link import EngineAddress, EngineLink, Sentence
from app.local.voice_client.ports import LOST_LINE, UNAVAILABLE_LINE, EngineDelegate
from tests.relay import Relay
from tests.test_client_turns import SEARCH, SUMMARY, model, rows, running, served, until  # noqa: F401 - `model` and `running` are fixtures

from .fake_engine import TOKEN
from .test_client_host import client_host, spoken
from .test_early_and_away import alone

CUT_S, WITHIN_S = 10.0, 15.0
SAID = split_into_clauses(LOST_LINE)            # as it is spoken
ways = pytest.mark.parametrize("seen", [False, True], ids=["nobody is told", "the client sees it"])


@asynccontextmanager
async def talk(app, *heard: str):
    """A conversation with the engine over a stretch of network that can be taken away: (the network, what was spoken, when it was first said)."""
    async with served(app) as http, Relay(http.base_url.port) as relay:
        class Through:
            address = EngineAddress(relay.url, TOKEN)
        host, ports, capture, _ = client_host(Through, [*heard, "goodbye"], config=VoiceConfig())
        assert await ports.delegate._link.check() and ports.delegate._link.keeps
        going: list[asyncio.Task] = []

        def begin() -> None:
            going.append(asyncio.create_task(host.run_session(capture, score=0.9, detector="fake")))

        async def says(words: str) -> None:
            async def there():
                if going and going[0].done():
                    going[0].result()
                return any(words in s for s in spoken(ports))
            await until(there, 40)
        yield relay, begin, says, lambda: spoken(ports)
        await asyncio.wait_for(going[0], 60)         # it goes on after the drop, to its farewell
        await ports.delegate._link.close()


async def conversations(app) -> int:
    return (await rows(app, "SELECT count(*) FROM meetings WHERE origin = 'wake'"))[0][0]


@ways
@pytest.mark.parametrize("when", ["before it arrives", "before the first word"])
async def test_a_timer_is_set_once_and_the_talk_goes_on(running, model, monkeypatch, when, seen):  # noqa: F811
    app, _ = running
    model.reply = ["Still here."]
    go, real = asyncio.Event(), voice_turns._frames

    async def held(turn, request):
        await go.wait()
        async for frame in real(turn, request):
            yield frame
    monkeypatch.setattr(voice_turns, "_frames", held)
    loop = asyncio.get_running_loop()
    async with talk(app, "set a timer for ten minutes", "are you still there") as (relay, begin, says, said):
        if when == "before it arrives":
            await relay.cut(seen=seen)
            go.set()
        began = loop.time()
        begin()
        if when == "before the first word":
            async def taken():
                return await rows(app, "SELECT 1 FROM reminders")
            await until(taken)
            began = loop.time()
            await relay.cut(seen=seen)
            go.set()
        await asyncio.sleep(CUT_S)
        await relay.back()
        await says("timer")
        assert loop.time() - began < WITHIN_S
        await says("Still here.")
    assert said()[:2] == SAID and said().count(SAID[0]) == 1 and UNAVAILABLE_LINE not in said()
    assert await rows(app, "SELECT count(*) FROM reminders") == [(1,)] and len(model.asked) == 1
    assert await conversations(app) == 1


@ways
async def test_an_answer_is_finished_from_where_it_was(running, model, seen):  # noqa: F811
    app, _ = running
    model.reply, model.hold = ["The first.", "The second."], asyncio.Event()
    loop = asyncio.get_running_loop()
    async with talk(app, "tell me two things") as (relay, begin, says, said):
        begin()
        await says("The first.")
        began = loop.time()
        await relay.cut(seen=seen)
        await asyncio.sleep(CUT_S / 2)
        model.hold.set()                    # the engine goes on meanwhile
        await asyncio.sleep(CUT_S / 2)
        await relay.back()
        await says("The second.")
        assert loop.time() - began < WITHIN_S
    assert said()[:4] == ["The first.", *SAID, "The second."]
    assert len(model.asked) == 1 and model.stopped == 0 and await conversations(app) == 1


async def test_a_search_is_made_once(running, model, monkeypatch):  # noqa: F811
    app, http = running
    await http.put("/v1/settings", json={"privacyMode": "connectors"})
    searched, go = [], asyncio.Event()

    async def search(query: str) -> str:
        searched.append(query)
        await go.wait()
        return "1. Desk: a desk (http://example.test)"
    monkeypatch.setattr(web_search, "search", search)
    model.reply = [SUMMARY]
    async with talk(app, SEARCH) as (relay, begin, says, _said):
        begin()

        async def looking():
            return searched
        await until(looking)
        await relay.cut()
        await asyncio.sleep(CUT_S / 2)
        go.set()
        await asyncio.sleep(CUT_S / 2)
        await relay.back()
        await says(SUMMARY)
    assert len(searched) == 1


async def reply(delegate: EngineDelegate, text: str) -> list[str]:
    return [s async for s in (await delegate.reply(text, "s", turn_id=str(uuid.uuid4()))).sentences]


async def test_after_a_minute_the_question_is_given_up_and_never_sent(running, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lost, "KEPT_FOR_S", 1.5)
    monkeypatch.setattr(lost, "SAY_AFTER_S", 0.5)
    app, _ = running
    async with served(app) as http, Relay(http.base_url.port) as relay:
        link = EngineLink(EngineAddress(relay.url, TOKEN))
        await link.check()
        await relay.cut(seen=True)
        assert await reply(EngineDelegate(link), "set a timer for ten minutes") == [LOST_LINE, UNAVAILABLE_LINE]
        assert await reply(EngineDelegate(link, alone()), "what is two plus two") == ["That's 4."]        # what needs no engine does not wait for it
        await relay.back()
        await asyncio.sleep(2)
        await link.close()
    assert await rows(app, "SELECT count(*) FROM reminders") == [(0,)]


async def test_who_speaks_over_the_reply_ends_it_at_the_engine_too(running, model):  # noqa: F811
    app, _ = running
    model.reply, model.hold = ["The first.", "The second."], asyncio.Event()
    async with served(app) as http:
        link = EngineLink(EngineAddress(str(http.base_url).rstrip("/"), TOKEN))
        await link.check()
        events = link.turn("tell me two things", turn_id=str(uuid.uuid4()))
        while not isinstance(await anext(events), Sentence):
            pass
        await events.aclose()

        async def stopped():
            return model.stopped == 1
        await until(stopped)
        await link.close()
