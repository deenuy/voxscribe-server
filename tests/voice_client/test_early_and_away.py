"""What the client sends before a turn is over, and what it says while its engine is away (VOX-WAK-013 item 9, VOX-RPL-013 item 8)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from voxscribe.profile.loader import load_profile
from voxscribe.session.ports import GATE_PASS, TurnDecision

from app.local.config import Config
from app.local.voice.partials import HeadStart
from app.local.voice_client import alone as away
from app.local.voice_client import link as link_mod
from app.local.voice_client.link import EngineLink
from app.local.voice_client.ports import UNAVAILABLE_LINE, EngineDelegate, EngineGate
from tests.testdb import TEST_DATABASE_URL

from .fake_engine import FakeEngine, says

PAUSE = TurnDecision(closes_turn=False, action="SilenceAction.HOLD", silence_ms=400)
SPEAKING, QUIET = SimpleNamespace(speaking=True), SimpleNamespace(speaking=False)


async def sentences(delegate: EngineDelegate, text: str) -> list[str]:
    return [s async for s in (await delegate.reply(text, "s", turn_id="00000000-0000-4000-8000-000000000001")).sentences]


async def _settled(delegate: EngineDelegate) -> None:
    while delegate._early:
        await asyncio.gather(*delegate._early, return_exceptions=True)
        await asyncio.sleep(0)


async def test_a_person_who_goes_on_takes_back_what_was_sent_and_the_turn_names_the_last_draft():
    async with FakeEngine(says("Fine.")) as engine:
        delegate = EngineDelegate(EngineLink(engine.address), head_start=True)
        said = ["how do rainbows form"]
        early = HeadStart(delegate, lambda: said[0], lambda _said: True)
        early.on(PAUSE, QUIET)
        await _settled(delegate)
        early.on(None, QUIET)                       # the pause goes on
        assert engine.withdrawn == []
        early.on(None, SPEAKING)
        await _settled(delegate)
        [(utterance, first)] = engine.numbered
        assert engine.withdrawn == [f"{utterance}?revision={first}"]
        said[0] = "how do rainbows form over the sea"
        early.on(PAUSE, QUIET)
        await _settled(delegate)
        assert await sentences(delegate, said[0]) == ["Fine."]
        assert engine.asked[0]["draft"] == {"utteranceId": utterance, "revision": 2} and engine.numbered[1] == (utterance, 2)
        delegate.turn_over()                        # it led to a reply: nothing to take back
        await _settled(delegate)
        assert len(engine.withdrawn) == 1
        early.on(PAUSE, QUIET)
        delegate.turn_over()                        # a turn that led to none
        await _settled(delegate)
        assert engine.withdrawn[1].split("?")[0] != utterance


async def test_nothing_is_sent_early_unless_it_was_turned_on():
    async with FakeEngine(says("Fine.")) as engine:
        delegate = EngineDelegate(EngineLink(engine.address))
        HeadStart(delegate, lambda: "how do rainbows form", lambda _said: True).on(PAUSE, QUIET)
        assert await sentences(delegate, "how do rainbows form") == ["Fine."]
        assert engine.drafts == [] and "draft" not in engine.asked[0]


def alone() -> away.Alone:
    return away.Alone(Config(database_url=TEST_DATABASE_URL, providers="fake"), load_profile(None))


async def test_while_the_engine_is_away_only_what_this_mac_can_do_is_answered_and_then_it_is_the_engines_again(monkeypatch):
    monkeypatch.setattr(link_mod, "CONNECT_WAIT_S", 0.0)
    engine = FakeEngine()
    async with engine:
        pass                                        # it had an address, and is gone
    delegate = EngineDelegate(EngineLink(engine.address), alone(), head_start=True)
    assert "4" in (await sentences(delegate, "what is two plus two"))[0]
    assert await sentences(delegate, "remind me to call Theo at five") == [away.NOT_SET]
    assert await sentences(delegate, "how do rainbows form") == [away.NOT_ALL]
    assert await sentences(delegate, "louder") == [] and delegate.control == "volume_up"
    assert await sentences(delegate, "goodbye") == [away.GOODBYE]
    engine.turns = [says("They are light.")]
    await engine.up()
    try:
        assert await sentences(delegate, "how do rainbows form") == ["They are light."]
        assert [a["text"] for a in engine.asked] == ["how do rainbows form"]        # nothing was kept to be done later
    finally:
        await engine.down()


@pytest.mark.parametrize("names", [False, True])
async def test_a_reminder_whose_connection_broke_is_not_said_to_be_unset(names):
    async with FakeEngine(["drop"], ["drop"], ["drop"], ["drop"]) as engine:
        engine.names_session = names
        delegate = EngineDelegate(EngineLink(engine.address), alone())
        assert await sentences(delegate, "remind me to call Theo at five") == [away.NOT_KNOWN]
        delegate._asked = True                      # "Shall I set it?"
        assert await sentences(delegate, "yes") == [away.NOT_KNOWN]
        assert EngineGate(delegate).check(away.NOT_KNOWN).decision == GATE_PASS


async def test_without_the_switch_there_is_one_line(monkeypatch):
    monkeypatch.setattr(link_mod, "CONNECT_WAIT_S", 0.0)
    engine = FakeEngine()
    async with engine:
        pass
    assert await sentences(EngineDelegate(EngineLink(engine.address)), "what is two plus two") == [UNAVAILABLE_LINE]
