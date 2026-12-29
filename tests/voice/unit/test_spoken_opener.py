"""The spoken opener of a voice turn (VOX-PSN-008): it takes the place of the thinking line, names the person at most once in a row,
is said only when rendered, and never with the switch off, in senior care or on a scripted line. Fake voices only; the real host
reply path runs, as in test_thinking_lines."""
from __future__ import annotations

from types import SimpleNamespace

from app.local.personal_style import store as style_store
from app.local.voice import expression, thinking, warm_speech
from app.local.voice.expression import NATURAL, THINKING
from app.local.voice.host import SessionBinding, SessionSettings
from tests.voice.unit.test_thinking_lines import LATE_S, THRESHOLD_S, Late, LineTalker, Speaker, _host, _kinds


def test_the_opener_names_the_person_once_and_not_in_two_lines_in_a_row():
    assert warm_speech.line_for(0, "Mara", False) == ("Sure, Mara. Let me check that.", True)
    assert warm_speech.line_for(0, "Mara", True) == ("Sure. Let me check that.", False)
    assert warm_speech.line_for(1, "", False) == ("Okay. Let me look.", False)


def test_the_lines_of_a_call_are_the_templates_with_and_without_the_name_and_have_no_digit():
    lines = warm_speech.clip_texts("Mara")
    assert len(lines) == 8 and len(set(lines)) == 8
    assert not any(ch.isdigit() for line in lines for ch in line)
    assert warm_speech.clip_texts(None) == ()


def test_a_model_sentence_equal_to_a_spoken_opener_is_kept_and_is_not_an_added_opener():
    async def sentences():
        yield "Sure, Mara. Let me check that."
        yield "The meeting is at noon."
    shape = expression.ReplyShape()
    out = [s async for s in expression.shape_reply(sentences(), previous_opener=None, shape=shape,
                                                    kept=frozenset({"Sure, Mara. Let me check that."}))]
    assert out[0] == "Sure, Mara. Let me check that." and shape.removed is None


async def test_nothing_is_spoken_with_the_switch_off_or_in_senior_care(monkeypatch):
    off = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(warmth=False)))
    assert await style_store.spoken_greeting(off) is None
    on = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(warmth=True)))
    monkeypatch.setattr(style_store, "product_mode", lambda _app: "seniorcare")
    assert await style_store.spoken_greeting(on) is None


async def test_an_opener_takes_the_place_of_the_thinking_line_names_once_and_is_not_said_before_it_is_rendered():
    host, ports = _host(Late(LATE_S))                                     # with no opener: the thinking line, as before
    with host._scope.session(SessionBinding()) as session:
        session.expressiveness = NATURAL
        await host._reply("s1", 1, "What is on my calendar?", turn_end_ms=ports.clock.mono_ms(), audio_q=None)
        assert _kinds(ports.audio_out) == ["line", "reply"] and session.last_thinking in THINKING
    host, ports = _host(Late(LATE_S))
    with host._scope.session(SessionBinding()) as session:
        session.expressiveness = NATURAL
        session.settings = SessionSettings(opener_name="Mara", opener_texts=warm_speech.clip_texts("Mara"))
        await host._reply("s1", 1, "What is on my calendar?", turn_end_ms=ports.clock.mono_ms(), audio_q=None)
        assert _kinds(ports.audio_out) == ["reply"]                       # not rendered yet: nothing is said
        await thinking.warm_openers(session, ports, host._line_pcm)
        await host._reply("s1", 2, "And tomorrow?", turn_end_ms=ports.clock.mono_ms(), audio_q=None)
        assert _kinds(ports.audio_out)[-2:] == ["line", "reply"]
        assert session.openers["line"] == "Let me check that, Mara." and session.openers["named"] is True
        await host._reply("s1", 3, "And the day after?", turn_end_ms=ports.clock.mono_ms(), audio_q=None)
        assert _kinds(ports.audio_out)[-2:] == ["line", "reply"]
        assert session.openers["line"] == "Sure. Let me look that up." and session.openers["named"] is False
        assert session.last_thinking == "opener" and session.last_thinking not in THINKING
