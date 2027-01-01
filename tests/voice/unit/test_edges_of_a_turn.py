"""What went wrong at the edges of a question in an evaluation of the voice: a date in two sentences, a season taken for a town, "there", the
library by its name, the name said twice, and a slow sentence that was closed too early. Rules only."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from voxscribe.session.ports import TurnDecision

from app.local import pre_router
from app.local.agents import rules
from app.local.agents.library import words
from app.local.tool_graphs import weather
from app.local.turns import one
from app.local.turns.text_reply import without_second_name
from app.local.voice.words_first import UNFINISHED_MS, WordsFirst

HERE = SimpleNamespace(timezone="UTC")


@pytest.mark.parametrize("asked", ["What day of the week is March 14th? 2027.", "What day of the week is March 14. 2027?", "What day of the week is 14 March? 2027.",
                                   "What day of the week is March 14, 2027?"])
def test_a_date_that_was_heard_as_two_sentences_is_one(asked):
    assert pre_router.route(asked, HERE) == ("clock", "March 14, 2027 is a Sunday.")


@pytest.mark.parametrize("asked", ["What does Bookhound have about Seneca?", "What does Booktown have about Seneca?", "what does book hound say about Seneca",
                                   "Ask Bookhound about Seneca.", "Search Bookhound for Seneca", "Hey Vox, does Bookhound have anything about Seneca?"])
def test_a_question_that_names_the_library_is_one_for_it(asked):
    ask = words.read(asked)
    assert ask is not None and ask.subject == "Seneca" and rules.plan(asked).kind == rules.LIBRARY


@pytest.mark.parametrize("said", ["How is my Bookhound project going?", "Bookhound is slow today.", "I live in Booktown.", "What do you think about Seneca?", "What's happening with Bookhound?",
                                  "What's the weather in Booktown?", "Does Booktown have a beach?"])
def test_words_about_the_program_or_a_town_are_no_question_for_the_library(said):
    assert words.read(said) is None


TALK = [{"role": "user", "content": "Let's talk about Lisbon, which country is it in?"}, {"role": "assistant", "content": "In Portugal, and not in Spain."},
        {"role": "user", "content": "What is it known for in May?"}]


@pytest.mark.parametrize("asked", ["What is the weather like there in spring?", "Is it cold there in winter?", "How warm is the weather there in October?"])
def test_a_season_is_no_town_and_no_forecast_knows_it(asked):
    meant = one.with_place(asked, TALK)
    assert "in Lisbon" in meant and weather.match(None, meant) is None and pre_router.route(meant, HERE) is None
    assert weather.match(None, asked) is None and not one.looks_up(SimpleNamespace(state=SimpleNamespace()), meant, None)


@pytest.mark.parametrize("asked", ["Who won the hot dog contest this summer?", "What's the latest on the cold case in Oslo this winter?", "Who won the rain dance prize in May?"])
def test_a_look_up_that_is_not_about_the_weather_stays_one(asked):
    assert not pre_router.of_a_season(asked) and one.looks_up(SimpleNamespace(state=SimpleNamespace()), asked, pre_router.route(asked, HERE))


def test_the_forecast_there_is_the_one_of_the_place_they_talk_about():
    assert weather.match(None, one.with_place("What's the weather like there?", TALK))["place"] == "Lisbon"
    assert weather.match(None, "What's the weather like in Springfield?")["place"] == "Springfield"
    for said in ("Will there be rain tomorrow?", "Is there snow in Oslo?", "Were you there?"):
        assert one.with_place(said, TALK) == said
    assert one.with_place("What's the weather like there?", []) == "What's the weather like there?"


@pytest.mark.parametrize("line, text, said", [("One moment, Mara.", "Mara, the sky is blue.", "The sky is blue."), ("One moment.", "Mara, the sky is blue.", "Mara, the sky is blue."),
                                              ("Let me see, Mara.", "Marathon runners know it.", "Marathon runners know it."), ("", "Mara, hello.", "Mara, hello.")])
def test_the_name_is_said_once(line, text, said):
    assert without_second_name(line, text) == said


def test_a_name_that_somebody_asks_about_is_not_denied_from_memory():
    for asked, reply in (("Who wrote it, was it Ada Lovelace?", "Nope, it was Grace Hopper. She wrote it."), ("Was it Ada Lovelase?", "Nope, it was Ada Lovelace.")):
        assert one.against_their_name(asked, reply)


class _Rules:
    """The turn detector: it ends the turn after 900 ms of silence, whatever was said."""

    speaking = False

    def __init__(self) -> None:
        self.stream_ms, self.over = 0, False

    def reset(self) -> None:
        pass

    def update_text(self, text: str) -> None:
        pass

    def silence_ms(self) -> int:
        return 0 if self.over else self.stream_ms

    def tick(self, ms: int) -> list[TurnDecision]:
        self.stream_ms = ms
        if ms < 900 or self.over:
            return []
        self.over = True
        return [TurnDecision(closes_turn=True, action="close", silence_ms=900)]


@pytest.mark.parametrize("written, ends", [
    ({600: "I would like to know."}, UNFINISHED_MS), ({1200: "I would like to know."}, UNFINISHED_MS),
    ({1200: "I would like to know", 1500: "I would like to know. Thank you."}, UNFINISHED_MS),         # nobody spoke: the quiet was written down
    ({600: "I would like to know", 1500: "I would like to know more."}, UNFINISHED_MS),
    ({1200: "What is the time?"}, 1200), ({600: "What is the time?"}, 900), ({600: "What is", 1100: "What was the time?"}, 1100)])
def test_words_that_cannot_be_an_end_keep_the_turn_open(written, ends):
    inner = _Rules()
    speech = WordsFirst(inner)
    for ms in range(100, 6000, 100):
        if ms in written:
            inner.stream_ms = ms
            speech.update_text(written[ms])
        if any(d.closes_turn for d in speech.tick(ms)):
            assert ms == ends
            return
    raise AssertionError("the turn never ended")
