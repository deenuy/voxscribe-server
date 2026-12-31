"""No turn ends before its last words are written down (VOX-TRN-002).

The end of a turn is judged by the pause and by the words, and the words come late: the recognizer needs a moment for them. The rule
then judged "What is the capital" while "of" was still being written, took it for finished, and the second half of a slow question was
lost. WordsFirst stands in front of the turn detector. When the rules end a turn whose last words are not there yet, it waits for them:

    the words come and read complete      the turn ends now
    the words come and are unfinished     it is held open up to HOLD_MS, as for any unfinished sentence
    no words come within LATE_MS          the turn ends, as without it

The person waits no longer for it: the answer needs those words anyway. It reads no sound and logs no word.
"""
from __future__ import annotations

import logging
from dataclasses import replace

from voxscribe.session.ports import TurnDecision
from voxscribe.silence_policy import assess_completeness

from app.local.voice.unfinished import as_judged

log = logging.getLogger("app.local.voice.words_first")

WORDS_MS = 400          # words that come this long after the last sound are those of the whole sentence, and not of a decode before it
LATE_MS = 1500
HOLD_MS = 1600          # as in end_of_turn.py


class WordsFirst:
    """A Speech port (voice/adapters/speech_heuristic.py) around another one."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self._forget()
        self._text = ""

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _forget(self) -> None:
        self._held: tuple[TurnDecision, int] | None = None      # the end of the turn that waits, and since when
        self._written = False                                   # the last words are there

    def reset(self) -> None:
        self._inner.reset()
        self._forget()
        self._text = ""

    def update_text(self, text: str) -> None:
        self._text = as_judged(text)
        self._written = self._written or self._held is not None or self._inner.silence_ms() >= WORDS_MS
        self._inner.update_text(text)

    def process(self, pcm_float32_mono) -> list[TurnDecision]:
        return self._judge(self._inner.process(pcm_float32_mono))

    def tick(self, stream_ms: int) -> list[TurnDecision]:
        return self._judge(self._inner.tick(stream_ms))

    def _judge(self, decisions: list[TurnDecision]) -> list[TurnDecision]:
        if self._inner.speaking:
            self._forget()
            return decisions
        if self._held is None:
            closing = next((d for d in decisions if d.closes_turn), None)
            if closing is None or self._written:
                return decisions
            self._held = (closing, self._inner.stream_ms)
            log.info("words first: the end of the turn waits for its last words silence_ms=%d", closing.silence_ms)
            return [d for d in decisions if d is not closing]
        closing, since = self._held
        waited = self._inner.stream_ms - since
        done = waited >= HOLD_MS or assess_completeness(self._text).complete if self._written else waited >= LATE_MS
        if not done:
            return []
        self._forget()
        return [replace(closing, silence_ms=closing.silence_ms + waited)]
