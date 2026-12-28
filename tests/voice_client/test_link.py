"""The engine link: which addresses are accepted, one reply as it streams, and every way it fails."""
from __future__ import annotations

import asyncio
import logging
import time

import pytest

from app.local.voice_client import link as link_mod
from app.local.voice_client.link import (
    REACHABLE,
    REFUSED,
    TOKEN_ENV,
    UNREACHABLE,
    URL_ENV,
    Began,
    Done,
    EngineLink,
    EngineSettingsError,
    EngineUnavailable,
    Sentence,
    read_address,
)

from .fake_engine import TOKEN, FakeEngine, done, says, sentence

HOST = "engine.example.test"


@pytest.mark.parametrize("url", [
    f"https://{HOST}", f"https://{HOST}:8443/", "http://127.0.0.1:9000", "http://localhost:9000",
    "http://[::1]:9000"])
def test_https_or_loopback_is_accepted(url):
    assert read_address({URL_ENV: url, TOKEN_ENV: TOKEN}).base_url == url.rstrip("/")


@pytest.mark.parametrize("url", [
    f"http://{HOST}", "http://192.168.1.20:9000", "http://127.0.0.1.example.test",
    f"https://user:pw@{HOST}", f"https://{HOST}/v1", f"https://{HOST}?token=x", f"ftp://{HOST}",
    HOST, "https://", f"https://{HOST}:port", ""])
def test_any_other_address_is_refused_without_repeating_it(url):
    with pytest.raises(EngineSettingsError) as caught:
        read_address({URL_ENV: url, TOKEN_ENV: TOKEN})
    assert HOST not in str(caught.value) and TOKEN not in str(caught.value)


@pytest.mark.parametrize("token", ["", "two\nlines", "café"])
def test_a_token_that_cannot_be_sent_is_refused(token):
    with pytest.raises(EngineSettingsError):
        read_address({URL_ENV: f"https://{HOST}", TOKEN_ENV: token})


def test_an_address_does_not_show_itself():
    shown = repr(read_address({URL_ENV: f"https://{HOST}", TOKEN_ENV: TOKEN}))
    assert HOST not in shown and TOKEN not in shown


async def _reply(link: EngineLink, text: str = "hello there", **kw) -> list:
    return [event async for event in link.turn(text, **kw)]


async def test_a_reply_arrives_sentence_by_sentence():
    gap = 0.3
    async with FakeEngine([sentence(0, "One."), gap, sentence(1, "Two.", "replace"),
                           done("s1", end=True)]) as engine:
        link = EngineLink(engine.address)
        times, got = [], []
        async for event in link.turn("hello there", turn_id="t1", session_id="s0"):
            times.append(time.monotonic())
            got.append(event)
        await link.close()
    assert got == [Sentence("One.", "pass"), Sentence("Two.", "replace"),
                   Done("s1", True, "llm")]
    assert times[1] - times[0] >= gap * 0.8                 # the first did not wait for the second
    assert engine.asked == [{"text": "hello there", "show": True, "turnId": "t1", "sessionId": "s0"}]
    assert engine.accepts == ["text/event-stream"] and link.state == REACHABLE


async def test_an_engine_that_does_not_stream_gives_the_same_reply():
    async with FakeEngine(says("One.", "Two.")) as engine:
        engine.plain = True
        link = EngineLink(engine.address)
        assert await _reply(link) == [Sentence("One.", "pass"), Sentence("Two.", "pass"), Done()]
        await link.close()


@pytest.mark.parametrize("steps, spoken, reason", [
    ([sentence(0, "One."), "drop"], 1, "broken_"),
    ([sentence(0, "One.")], 1, "ended_early"),
    ([sentence(0, "One.", "refuse"), done()], 0, "undecided_sentence"),
    ([{"event": "sentence", "data": {"index": 0, "text": "One."}}], 0, "undecided_sentence"),
    ([sentence(1, "Two."), sentence(0, "One."), done()], 1, "out_of_order"),
    ([sentence(0, "One."), sentence(0, "One."), done()], 1, "out_of_order"),
    ([{"event": "done", "data": "text"}], 0, "not_understood"),
])
async def test_a_reply_that_is_cut_short_or_wrong_says_so(steps, spoken, reason):
    async with FakeEngine(steps) as engine:
        link = EngineLink(engine.address)
        got = []
        with pytest.raises(EngineUnavailable) as caught:
            async for event in link.turn("hello there"):
                got.append(event)
        await link.close()
    assert len(got) == spoken and caught.value.reason.startswith(reason)


async def test_a_connection_that_breaks_before_the_reply_is_tried_once_more():
    async with FakeEngine(["drop"], says("Here."), ["drop"], ["drop"], says("Late.")) as engine:
        link = EngineLink(engine.address)
        assert (await _reply(link, turn_id="t1"))[0] == Sentence("Here.", "pass")
        assert [a["turnId"] for a in engine.asked] == ["t1", "t1"]      # one turn, not two
        with pytest.raises(EngineUnavailable):
            await _reply(link, turn_id="t2")
        assert len(engine.asked) == 4
        await link.close()


async def test_the_conversation_is_known_before_the_reply():
    async with FakeEngine([sentence(0, "One."), "hang"]) as engine:
        engine.names_session = True
        link = EngineLink(engine.address)
        reply = link.turn("hello there")
        assert await anext(reply) == Began("engine-session")
        await reply.aclose()
        await link.close()


async def test_unknown_events_are_passed_over():
    async with FakeEngine([{"event": "later", "data": {}}, *says("One.")]) as engine:
        link = EngineLink(engine.address)
        assert (await _reply(link))[0] == Sentence("One.", "pass")
        await link.close()


async def test_a_refused_token_and_a_failing_engine_are_told_apart():
    async with FakeEngine() as engine:
        engine.token = "another"
        link = EngineLink(engine.address)
        with pytest.raises(EngineUnavailable) as caught:
            await _reply(link)
        assert caught.value.reason == REFUSED == link.state
        engine.token, engine.status = TOKEN, 500
        with pytest.raises(EngineUnavailable) as caught:
            await _reply(link)
        assert caught.value.reason == "status_500" and link.state == REACHABLE
        await link.close()


async def test_a_slow_engine_is_waited_for(monkeypatch):
    monkeypatch.setattr(link_mod, "SLOW_CHECK_S", 0.05)
    async with FakeEngine([0.4, *says("Here it is.")]) as engine:
        link = EngineLink(engine.address)
        assert (await _reply(link))[0] == Sentence("Here it is.", "pass")
        await link.close()
        assert engine.checks >= 3                      # it was asked whether it is there


async def test_an_engine_that_dies_during_a_reply_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(link_mod, "SLOW_CHECK_S", 0.05)
    monkeypatch.setattr(link_mod, "CHECK_TIMEOUT_S", 0.1)
    async with FakeEngine(["hang"]) as engine:
        link = EngineLink(engine.address)
        reply = asyncio.ensure_future(_reply(link))
        await asyncio.sleep(0.1)
        engine.answering = False                       # the machine is there, the engine is not
        with pytest.raises(EngineUnavailable) as caught:
            await asyncio.wait_for(reply, 2)
        assert caught.value.reason == UNREACHABLE == link.state
        await link.close()


async def test_a_cancel_that_is_swallowed_once_still_ends_the_task():
    async def stubborn():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            pass                            # came out of the HTTP library as something else
        await asyncio.sleep(3600)

    task = asyncio.ensure_future(stubborn())
    await asyncio.sleep(0)
    await asyncio.wait_for(link_mod.end_task(task), 2)
    assert task.cancelled()


async def test_a_network_that_comes_back_answers_the_turn(monkeypatch):
    monkeypatch.setattr(link_mod, "CONNECT_RETRY_S", 0.05)
    engine = FakeEngine(says("Back again."))
    await engine.up()
    address = engine.address
    await engine.down()
    link = EngineLink(address)
    reply = asyncio.ensure_future(_reply(link))
    await asyncio.sleep(0.3)
    await engine.up()
    try:
        assert (await asyncio.wait_for(reply, 3))[0] == Sentence("Back again.", "pass")
        assert len(engine.asked) == 1                  # it was sent once
    finally:
        await link.close()
        await engine.down()


async def test_an_engine_known_to_be_down_is_not_waited_for():
    engine = FakeEngine()
    await engine.up()
    address = engine.address
    await engine.down()
    link = EngineLink(address)
    assert not await link.check()
    began = time.monotonic()
    with pytest.raises(EngineUnavailable):
        await _reply(link)
    assert time.monotonic() - began < 1.0
    await engine.up()
    assert await link.check() and link.state == REACHABLE
    await link.close()
    await engine.down()


async def test_stopping_a_reply_hangs_up_on_the_engine():
    async with FakeEngine([sentence(0, "One."), "hang"]) as engine:
        link = EngineLink(engine.address)
        reply = link.turn("hello there")
        assert await anext(reply) == Sentence("One.", "pass")
        await reply.aclose()
        for _ in range(100):
            if engine.dropped:
                break
            await asyncio.sleep(0.01)
        assert engine.dropped == 1
        await link.close()


async def test_the_person_is_named_only_once_known_and_a_new_connection_follows_sleep():
    async with FakeEngine(says("One."), says("Two.")) as engine:
        link = EngineLink(engine.address)
        await _reply(link)
        link.set_identity("who-they-are")
        await link.reconnect()
        await _reply(link)
        assert engine.identities == [None, "who-they-are"]
        await link.close()


async def test_the_event_stream_goes_on_where_it_stopped(monkeypatch):
    monkeypatch.setattr(link_mod, "CHECK_AGAIN_S", 0.02)
    async with FakeEngine() as engine:
        engine.happened = [{"event": "a", "data": {"n": 1}},
                           {"event": "b", "data": "not an object"},
                           {"event": "c", "data": {"n": 3}, "drop": True},
                           {"event": "d", "data": {"n": 4}}]
        link = EngineLink(engine.address)
        events = link.events()
        got = [await asyncio.wait_for(anext(events), 5) for _ in range(3)]
        await events.aclose()
        await link.close()
    assert got == [("a", {"n": 1}), ("c", {"n": 3}), ("d", {"n": 4})]
    assert engine.resumed == [None, "3"]


async def test_a_due_line_is_given_once():
    async with FakeEngine() as engine:
        engine.due = {"r1": "Time's up."}
        link = EngineLink(engine.address)
        assert await link.due_line("r1") == "Time's up."
        assert await link.due_line("r1") is None
        await link.close()
        assert await link.due_line("r1") is None               # closed: no line, no failure


async def test_nothing_private_is_logged(caplog):
    caplog.set_level(logging.DEBUG, logger="app.local")
    async with FakeEngine(says("A private answer."), [sentence(0, "Half"), "drop"]) as engine:
        link = EngineLink(engine.address)
        await _reply(link, "a private question")
        with pytest.raises(EngineUnavailable):
            await _reply(link, "a private question")
        await link.close()
        port = str(engine.port)
    text = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("app.local"))
    assert text and not any(s in text for s in ("private", "Half", TOKEN, port))
