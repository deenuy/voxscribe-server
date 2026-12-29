"""The audio model's hint: watching changes nothing and is counted, on it ends or holds a turn (VOX-TRN-003)."""
from __future__ import annotations

import time

import numpy as np
import pytest
from voxscribe.session.ports import TurnDecision

from app.local.voice.turn_hint import OFF, ON, WATCH, HintedSpeech, load

CHUNK_MS = 32
SOUND = np.zeros(512, dtype=np.float32)


class Rules:
    """The turn detector: it ends a turn after 0.9 s of silence. `pauses` are the times at which nobody speaks."""

    speaking = False

    def __init__(self, *pauses: tuple[int, int]) -> None:
        self.pauses, self.stream_ms = pauses, 0

    def silence_ms(self) -> int:
        return next((self.stream_ms - a for a, b in self.pauses if a <= self.stream_ms < b), 0)

    def update_text(self, text: str) -> None:
        pass

    def reset(self) -> None:
        self.stream_ms = 0

    def process(self, _pcm) -> list[TurnDecision]:
        self.stream_ms += CHUNK_MS
        self.speaking = self.silence_ms() == 0
        return [TurnDecision(closes_turn=True, action="rules", silence_ms=self.silence_ms())] if self.silence_ms() >= 900 else []


def heard(rules: Rules, sure, mode: str, text: str = "What is the weather today?") -> tuple[int | None, HintedSpeech]:
    speech = HintedSpeech(rules, lambda _sound: sure(rules.stream_ms) if callable(sure) else sure, mode)
    speech.update_text(text)
    for _ in range(200):
        for d in speech.process(SOUND):
            if d.closes_turn:
                return rules.stream_ms, speech
        if speech._answer is not None:
            while not speech._answer.done():
                time.sleep(0.001)
    return None, speech


def test_watching_ends_no_turn_and_counts_what_it_would_have_done():
    alone, _ = heard(Rules((1000, 1700), (2500, 9000)), 0.5, WATCH)
    ended, speech = heard(Rules((1000, 1700), (2500, 9000)), 0.95, WATCH)
    assert ended == alone
    c = speech.counted()
    assert (c.pauses, c.went_on, c.early, c.wrong, c.held) == (2, 1, 2, 1, 0) and 350 <= c.saved_ms <= 450
    assert speech.counted() is None                 # each turn's own


def test_switched_on_it_ends_a_finished_question_sooner_and_waits_for_an_unfinished_one():
    alone, _ = heard(Rules((1000, 9000)), 0.5, WATCH)
    sooner, _ = heard(Rules((1000, 9000)), 0.95, ON)
    later, _ = heard(Rules((1000, 9000)), 0.05, ON)
    assert sooner < alone - 300 and later > alone + 1000
    assert heard(Rules((1000, 2100), (3000, 9000)), lambda ms: 0.05 if ms < 2500 else 0.95, ON)[0] > 3000     # one turn


@pytest.mark.parametrize("mode", [OFF, WATCH, ON])
def test_without_its_file_there_is_no_hint(mode, tmp_path):
    assert load(mode, str(tmp_path / "missing.onnx")) is None
