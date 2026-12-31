"""A "mm-hm" while Vox speaks holds the reply for a moment and does not end it; "stop" silences it at once and ends it (VOX-TRN, barge-in)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from app.local.voice.barge_in import BARGE_IN, BargeInDetector, is_listening

CHUNK = 512
LOUD, QUIET = np.full(CHUNK, 0.1, dtype=np.float32), np.zeros(CHUNK, dtype=np.float32)


class Speaker:
    def __init__(self) -> None:
        self.holds: list[bool] = []

    def hold(self, on: bool) -> None:
        self.holds.append(on)


async def _said(chunks, words: str, *, ending: bool = False):
    detector, out, q = BargeInDetector(), Speaker(), asyncio.Queue()
    for chunk in [QUIET] * 14 + chunks:
        q.put_nowait(chunk)
    held: list = []
    recognizer = SimpleNamespace(confirm_words=lambda sound: [SimpleNamespace(word=w) for w in words.split()])
    while True:
        held.append(q.get_nowait())
        if BARGE_IN in detector.feed(held[-1], playing=True):
            break
    return await detector.only_listening(out, q, held, recognizer, ending=lambda: ending), out.holds, detector


@pytest.mark.parametrize("words, goes_on", [("Mm-hmm.", True), ("right", True), ("Okay.", True), ("", True), ("Stop.", False), ("wait what", False)])
async def test_the_reply_is_silent_at_once_and_goes_on_only_when_the_person_listens(words, goes_on):
    listening, holds, detector = await _said([LOUD] * 14 + [QUIET] * 40, words)
    assert listening is goes_on and holds == ([True, False] if goes_on else [True])
    assert goes_on or len(detector.heard) >= 14                 # what they said opens the next turn, from its beginning


async def test_who_goes_on_speaking_has_the_floor_without_a_look_at_the_words():
    listening, holds, _ = await _said([LOUD] * 60, "okay")
    assert listening is False and holds == [True]


async def test_a_yes_to_the_question_that_ends_the_reply_is_an_answer():
    listening, holds, _ = await _said([LOUD] * 14 + [QUIET] * 40, "yes", ending=True)
    assert listening is False and holds == []


def test_which_words_only_say_that_somebody_listens():
    assert all(is_listening(t) for t in ("mm hm", "Uh-huh.", "right, right", "Oh wow!", "I see."))
    assert not any(is_listening(t) for t in ("no", "stop", "right, but why", "okay so tell me more", "hold on"))
