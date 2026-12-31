"""A slow question is heard to its end: its last words are judged, not those before them (VOX-TRN-002)."""
from __future__ import annotations

import pytest
from voxscribe.session.ports import TurnDecision

from app.local.voice.unfinished import is_unfinished
from app.local.voice.words_first import HOLD_MS, LATE_MS, WordsFirst

END = TurnDecision(closes_turn=True, action="SilenceAction.CLOSE", silence_ms=900)
STEP = 100


class Detector:
    def __init__(self) -> None:
        self.stream_ms, self.speaking, self.quiet, self.text = 0, False, 0, ""

    def reset(self) -> None:
        pass

    def update_text(self, text: str) -> None:
        self.text = text

    def silence_ms(self) -> int:
        return self.quiet

    def tick(self, ms: int, ends: bool = False) -> list[TurnDecision]:
        self.stream_ms = ms
        return [END] if ends else []


def _ends_after(speech: WordsFirst, inner: Detector, words: dict[int, str]) -> int:
    """How long after the rules would have ended the turn it really ends. `words`: what is written down, and when."""
    assert not any(d.closes_turn for d in speech._judge(inner.tick(0, ends=True)))
    for ms in range(STEP, 5000, STEP):
        if ms in words:
            speech.update_text(words[ms])
        if any(d.closes_turn for d in speech._judge(inner.tick(ms))):
            return ms
    raise AssertionError("the turn never ended")


@pytest.mark.parametrize("words, after", [({300: "What is the capital of Portugal?"}, 300), ({300: "What is the capital of?"}, HOLD_MS), ({}, LATE_MS)])
def test_the_end_of_a_turn_waits_for_its_last_words(words, after):
    inner = Detector()
    speech = WordsFirst(inner)
    speech.update_text("What is the capital")               # written before the last word was said
    assert _ends_after(speech, inner, words) == after


def test_words_that_are_there_already_cost_nothing_and_who_goes_on_speaking_is_not_cut():
    inner = Detector()
    speech = WordsFirst(inner)
    inner.quiet = 600
    speech.update_text("What is the capital of Portugal?")
    assert speech._judge(inner.tick(0, ends=True)) == [END]
    speech.reset()
    inner.quiet = 0
    assert speech._judge(inner.tick(0, ends=True)) == []
    inner.speaking = True
    assert speech._judge(inner.tick(100)) == []
    inner.speaking = False
    assert speech._judge(inner.tick(LATE_MS * 3)) == []     # what was held is over


def test_what_ends_no_sentence():
    for text in ("What is the capital of?", "Schedule a call with", "I would like to know", "It was the", "Bread and.", "How many d-"):
        assert is_unfinished(text), text
    for text in ("What are you made of?", "What are you looking for?", "Who are you with?", "Portugal."):
        assert not is_unfinished(text), text
