"""The line before a spoken answer that is slow (VOX-PSN-008), over POST /v1/voice/turns. Real: the application, its sessions, router, gate and records.
The reply model is made up and answers late, and so is the person."""
from __future__ import annotations

import dataclasses

import pytest

from app.local.personal_style import warmth
from app.local.personal_style.store import Styles
from app.local.personal_style.words import Style
from app.local.turns import closer
from tests.test_calendar_turns import stream
from tests.test_client_turns import model, running, said, say  # noqa: F401 - fixtures

COACH, ANSWER = "What does a career coach do?", "A coach helps people plan their work."
LINES = tuple(line.split("{who}")[0] for line in warmth.LATE)


@pytest.fixture
async def slow(running, model, monkeypatch):  # noqa: F811
    app, http = running
    monkeypatch.setattr(closer, "LATE_S", 0.05)
    app.state.settings = dataclasses.replace(app.state.settings, warmth=True)
    await Styles.for_app(app).save(Style(greetings="warm", preferred_name="Mara", speak_while_working=True))
    model.reply, model.first_token_s = [ANSWER], 0.5
    return app, http


def texts(answer: dict) -> list[str]:
    return [s["text"] for s in answer["sentences"]]


async def test_a_slow_answer_has_a_line_before_it_and_the_name_is_said_once(slow, model):  # noqa: F811
    _app, http = slow
    first = await say(http, COACH)
    line, answer, *close = texts(first)
    assert line.startswith(LINES) and line.endswith(", Mara.") and answer == ANSWER and len(close) == 1 and "Mara" not in close[0]
    assert [s["progress"] for s in first["sentences"]] == [True, False, False]
    second = await say(http, "How do bees sleep?", first["sessionId"])
    assert texts(second)[0].startswith(LINES) and texts(second)[0] != line and "Mara" not in said(second)
    assert [m["content"] for m in model.asked[-1]["history"] if m["role"] == "assistant"] == [ANSWER]


async def test_a_quick_answer_and_small_talk_have_none(slow, model):  # noqa: F811
    _app, http = slow
    model.reply = ["I'm well."]
    assert not texts(await say(http, "How are you?"))[0].startswith(LINES)
    assert not texts(await say(http, "what time is it"))[0].startswith(LINES)


async def test_it_is_said_only_when_the_person_chose_it_and_never_on_a_screen(slow):
    app, http = slow
    assert texts(await say(http, COACH, screen=True)) == [ANSWER]
    await Styles.for_app(app).save(Style(greetings="warm", preferred_name="Mara"))
    assert texts(await say(http, COACH))[0] == ANSWER


async def test_with_no_answer_the_person_still_hears_that_there_is_none(slow, model):  # noqa: F811
    _app, http = slow
    model.reply = []
    heard = await say(http, COACH)
    assert texts(heard)[0].startswith(LINES) and len(heard["sentences"]) == 2 and heard["sentences"][1]["decision"] == "replace"


async def test_what_is_shown_comes_with_the_answer_and_not_with_the_line_before_it(slow):
    _app, http = slow
    kinds = [kind for kind, _ in await stream(http, COACH)]
    assert kinds[:3] == ["sentence", "look", "sentence"] and kinds.count("look") == 1 and kinds[-1] == "done"


def test_every_line_is_true_whatever_comes_next_and_is_taken_off_again():
    for turn in range(4):
        line = warmth.spoken("late", turn, "Ann-Marie")
        assert len(line.split()) <= 6 and not any(ch.isdigit() for ch in line) and "check" not in line and "look" not in line
        assert warmth.bare(f"{line} {ANSWER}") == ANSWER and warmth.bare(line) == line
