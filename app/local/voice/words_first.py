"""No turn ends before its last words are written down (VOX-TRN-002).

The end of a turn is judged by the pause and by the words, and the words come late: the recognizer needs a moment for them. The rule
then judged "What is the capital" while "of" was still being written, took it for finished, and the second half of a slow question was
lost. WordsFirst stands in front of the turn detector. When the rules end a turn whose last words are not there yet, it waits for them:

    the words come and read complete      the turn ends now
    the words come and are unfinished     it is held open until UNFINISHED_MS of silence
    no words come within LATE_MS          the turn ends, as without it

Words that cannot be an end ("I would like to know", voice/unfinished.py) hold a turn open for that long whatever the rules say. In the same
silence nothing can be added to them: the recognizer sometimes writes another word or two for the quiet, and then they read as finished.

The person waits no longer for it: the answer needs those words anyway. It reads no sound and logs no word.
"""
from __future__ import annotations

import logging
import re
from dataclasses import replace

from voxscribe.session.ports import TurnDecision
from voxscribe.silence_policy import assess_completeness

from app.local.voice.unfinished import as_judged, is_unfinished

log = logging.getLogger("app.local.voice.words_first")

WORDS_MS = 400          # words that come this long after the last sound are those of the whole sentence, and not of a decode before it
LATE_MS = 1500
MAYBE_MS = 1600         # longer than the rules, for words that only the kernel takes for unfinished. As in end_of_turn.py
HOLD_MS = 2100          # the same for words that cannot be an end: somebody who says "I would like to know" looks for the rest for two seconds
UNFINISHED_MS = 900 + HOLD_MS       # all of the silence then, whenever the rules would have ended the turn


def _begins(text: str, with_these: str) -> bool:
    """Whether `text` is `with_these` and something after it."""
    longer, words = re.findall(r"[a-z0-9']+", text.lower()), re.findall(r"[a-z0-9']+", with_these.lower())
    return len(longer) > len(words) and longer[:len(words)] == words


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
        self._open_words = ""                                   # what was written in this silence, when it cannot be an end

    def reset(self) -> None:
        self._inner.reset()
        self._forget()
        self._text = ""

    def update_text(self, text: str) -> None:
        quiet = self._held is not None or self._inner.silence_ms() >= WORDS_MS
        if quiet and self._open_words and _begins(text, self._open_words):
            return                                              # nobody spoke since: these words are the quiet's
        self._text = as_judged(text)
        self._written = self._written or quiet
        self._open_words = text if quiet and is_unfinished(text) else ""
        self._inner.update_text(text)

    def process(self, pcm_float32_mono) -> list[TurnDecision]:
        return self._judge(self._inner.process(pcm_float32_mono))

    def tick(self, stream_ms: int) -> list[TurnDecision]:
        return self._judge(self._inner.tick(stream_ms))

    def _judge(self, decisions: list[TurnDecision]) -> list[TurnDecision]:
        if self._inner.speaking:
            self._forget()
            return decisions
        unfinished = is_unfinished(self._text)
        if self._held is None:
            closing = next((d for d in decisions if d.closes_turn), None)
            if closing is None or self._written and not (unfinished and closing.silence_ms < UNFINISHED_MS):
                return decisions
            self._held = (closing, self._inner.stream_ms)
            log.info("words first: the end of the turn waits for %s silence_ms=%d", "the rest" if unfinished else "its last words", closing.silence_ms)
            return [d for d in decisions if d is not closing]
        closing, since = self._held
        waited = self._inner.stream_ms - since
        if unfinished:
            done = closing.silence_ms + waited >= UNFINISHED_MS
        else:
            done = waited >= MAYBE_MS or assess_completeness(self._text).complete if self._written else waited >= LATE_MS
        if not done:
            return []
        self._forget()
        return [replace(closing, silence_ms=closing.silence_ms + waited)]
