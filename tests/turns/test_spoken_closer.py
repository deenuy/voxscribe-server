"""The close of a spoken answer, over POST /v1/voice/turns as the voice client asks it (VOX-PSN-008). Real: the application, its sessions, router, gate,
tool runtime and records. The reply model, the calendar helper and the web search are made up, and so is the person."""
from __future__ import annotations

import dataclasses

import pytest

from app.local.personal_style import store as style_store
from app.local.personal_style import warmth
from app.local.personal_style.store import Styles
from app.local.personal_style.words import Style
from app.local.tool_graphs import web_search as search_lines
from app.local.tools import web_search
from app.local.turns.closer import empty
from app.local.voice import delegate_lane as dl
from tests.test_calendar_turns import ASK, calendar  # noqa: F401 - fixture
from tests.test_client_turns import _allow_network, model, running, said, say  # noqa: F401 - fixtures

COACH = "What does a career coach do?"
ANSWER = "A coach helps people plan their work."
OFFERS, CLOSES = warmth.SPOKEN["web"], tuple(line.split("{who}")[0] for line in warmth.SPOKEN["close"])


async def warm(app, http, *, greetings: str = "warm", web: bool = False) -> None:
    if web:
        await _allow_network(http, app)
    app.state.settings = dataclasses.replace(app.state.settings, warmth=True)
    await Styles.for_app(app).save(Style(greetings=greetings, preferred_name="Mara"))


def last(answer: dict) -> str:
    return answer["sentences"][-1]["text"]


@pytest.fixture
def asked_of_the_web(monkeypatch) -> list[str]:
    sent: list[str] = []

    async def fake(query: str) -> str:
        sent.append(query)
        return "1. Coaching: what it is (http://example.test)"

    monkeypatch.setattr(web_search, "search", fake)
    return sent


async def test_an_answer_ends_with_a_real_offer_and_a_yes_carries_it_out(running, model, asked_of_the_web):  # noqa: F811
    app, http = running
    await warm(app, http, web=True)
    model.reply = [ANSWER]
    first = await say(http, COACH)
    assert said(first).startswith(ANSWER) and last(first) in OFFERS and asked_of_the_web == []
    yes = await say(http, "yes please", first["sessionId"])
    assert yes["route"] == "delegate" and said(yes) == dl.DELEGATING_PHRASE and yes["sessionId"] == first["sessionId"]
    delegate = app.state.client_sessions._open[first["sessionId"]].delegate
    for task in delegate.lane.active():
        await delegate.lane.wait(task.task_id)
    assert len(asked_of_the_web) == 1 and "career coach" in asked_of_the_web[0]


async def test_a_no_ends_the_offer_and_nothing_is_searched(running, model, asked_of_the_web):  # noqa: F811
    app, http = running
    await warm(app, http, web=True)
    model.reply = [ANSWER]
    first = await say(http, COACH)
    no = await say(http, "no", first["sessionId"])
    assert said(no) == "Okay." and asked_of_the_web == [] and len(model.asked) == 1


async def test_the_offer_is_over_when_the_person_asks_something_else(running, model, asked_of_the_web):  # noqa: F811
    app, http = running
    await warm(app, http, web=True)
    model.reply = [ANSWER]
    first = await say(http, COACH)
    other = await say(http, "How does a sourdough starter work?", first["sessionId"])
    assert said(other).startswith(ANSWER) and last(other) not in OFFERS and last(other).startswith(CLOSES)
    assert asked_of_the_web == [] and not app.state.client_sessions._open[first["sessionId"]].delegate.closer.has_pending(first["sessionId"])


async def test_without_the_web_nothing_is_offered_the_name_is_not_said_twice_running_and_the_model_never_sees_a_close(running, model):  # noqa: F811
    app, http = running
    await warm(app, http)
    model.reply = [ANSWER]
    first = await say(http, COACH)
    second = await say(http, "How does a sourdough starter work?", first["sessionId"])
    third = await say(http, "How do bees sleep?", first["sessionId"])
    assert [("Mara" in last(a), last(a).startswith(CLOSES)) for a in (first, second, third)] == [(True, True), (False, True), (True, True)]
    assert len({last(a).split(",")[0].rstrip(".") for a in (first, second, third)}) == 3
    assert [m["content"] for m in model.asked[-1]["history"] if m["role"] == "assistant"] == [ANSWER, ANSWER]


@pytest.mark.parametrize(("text", "reply"), [("How are you?", "I'm well."), (COACH, "Do you mean a coach for work?"), ("what time is it", ANSWER)])
async def test_small_talk_a_question_back_and_the_time_have_no_close(running, model, text, reply):  # noqa: F811
    app, http = running
    await warm(app, http)
    model.reply = [reply]
    answer = await say(http, text)
    assert not last(answer).startswith(CLOSES) and last(answer) not in OFFERS


async def test_a_tool_that_worked_has_a_close_and_one_that_failed_has_none(calendar, model):  # noqa: F811
    app, http, helper = calendar
    await warm(app, http)
    many = await say(http, ASK)
    assert last(many) == "Shall I go through the rest?"                 # its own offer stands alone
    helper.events = helper.events[:1]
    one = await say(http, ASK)
    assert "Entry 0" in said(one) and last(one).startswith(CLOSES)
    await helper.close()
    assert not last(await say(http, ASK)).startswith(CLOSES)


async def test_off_light_on_a_screen_and_in_another_product_the_answer_is_as_it_was(running, model, monkeypatch):  # noqa: F811
    app, http = running
    model.reply = [ANSWER]
    await Styles.for_app(app).save(Style(greetings="warm", preferred_name="Mara"))
    assert said(await say(http, COACH)) == ANSWER                         # the engine has it off
    await warm(app, http, greetings="light")
    assert said(await say(http, COACH)) == ANSWER
    await warm(app, http)
    assert said(await say(http, COACH, screen=True)) == ANSWER
    monkeypatch.setattr(style_store, "product_mode", lambda _app: "seniorcare")
    assert said(await say(http, COACH)) == ANSWER


def test_every_close_is_short_true_without_a_number_and_taken_off_again():
    lines = [warmth.spoken(kind, n, name) for kind in warmth.SPOKEN for n in range(4) for name in ("", "Ann-Marie")]
    assert all(len(line.split()) <= 12 and not any(ch.isdigit() for ch in line) for line in lines)
    assert not any(word in line.lower() for line in lines for word in ("saved", "done", "remember", "i'll", "sent", "added"))
    assert all(warmth.bare(f"{ANSWER} {line}") == ANSWER for line in lines) and warmth.bare(ANSWER) == ANSWER


@pytest.mark.parametrize("said_", [search_lines.NOTHING, search_lines.NOT_CLEAR, "I can't reach your calendar right now.", "I could not open that.", "I don\u2019t know that one.", "I'm not sure about that.", "I couldn't find that list in Things."])
def test_an_answer_that_has_none_gets_no_close(said_):
    assert empty(f"I'm looking that up. {said_}")


@pytest.mark.parametrize("said_", [ANSWER, "You have one event tomorrow. At noon, Lunch.", "Twelve degrees, and dry until evening.", "Bees rest with their legs locked, and do not close their eyes."])
def test_an_answer_that_is_one_may_have_a_close(said_):
    assert not empty(said_)
