"""What a recognizer has written so far against what it writes next: whether a reply that was begun early still fits, and
whether a partial is steady enough to stand in for the final text. HeadStart says when a delegate may begin early, and
when it has to stop."""
from __future__ import annotations

import re
from collections.abc import Callable

from voxscribe.silence_policy import assess_completeness

# Words a final flush may add without changing the meaning; any other added word cancels the
# speculative reply (owner-decided 2026-10-17).
FUNCTION_WORDS = frozenset({
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "is", "it", "this", "that", "i", "you", "my",
    "your", "we", "me", "s", "ll", "d", "re", "ve", "m", "t",
})

# A partial is stable when it revises at most this share of the words the previous partial had
# (words appended after them are new speech, not drift).
DRIFT_GATE_THRESHOLD = 0.15


def spec_text_changed(pre: str, final: str) -> bool:
    """True when the final text is not the pre-flush text plus function words only."""
    pre_words = re.sub(r"[^\w\s]", " ", pre.lower()).split()
    final_words = re.sub(r"[^\w\s]", " ", final.lower()).split()
    if final_words[:len(pre_words)] != pre_words:
        return True
    return any(w not in FUNCTION_WORDS for w in final_words[len(pre_words):])


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", text.lower()).split()


def partial_drift(previous: str, latest: str) -> float:
    """Word error of the latest partial against the previous one, over the previous one's words.

    Words the latest partial appends after them are new speech and do not count as drift."""
    ref = _words(previous)
    if not ref:
        return 0.0
    hyp = _words(latest)[:len(ref)]
    row = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        prev_diag, row[0] = row[0], i
        for j, h in enumerate(hyp, 1):
            prev_diag, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev_diag + (r != h))
    return row[-1] / len(ref)


class StablePartial:
    """The open utterance's last stable partial, the fallback when the final decode is late."""

    def __init__(self) -> None:
        self._previous = ""
        self.text = ""

    def update(self, partial: str) -> None:
        if not self._previous or partial_drift(self._previous, partial) <= DRIFT_GATE_THRESHOLD:
            self.text = partial
        self._previous = partial

    def clear(self) -> None:
        """A stable segment ended the utterance: its text is in the turn's stable texts now."""
        self._previous = self.text = ""


class HeadStart:
    """A finished thought and a pause: a delegate that can may get its answer ready (`prepare`). When the person goes on
    speaking it is told at once (`withdraw`), and not only when the turn turns out to hold other words (VOX-RPL-001)."""

    def __init__(self, delegate, said: Callable[[], str], allowed: Callable[[str], bool]) -> None:
        self._prepare, self._withdraw = getattr(delegate, "prepare", None), getattr(delegate, "withdraw", None)
        self._said, self._allowed = said, allowed
        self._begun = False

    def on(self, decision, speech) -> None:
        """After each chunk: what the turn policy decided about it, or None, and the detector itself."""
        if self._prepare is None:
            return
        if decision is not None and "SilenceAction" in decision.action:
            from app.local.voice.unfinished import as_judged  # lazy: boundary test

            said = self._said()
            if assess_completeness(as_judged(said)).complete and self._allowed(said):
                self._begun = True
                self._prepare(said)
        elif self._begun and self._withdraw is not None and getattr(speech, "speaking", False):
            self._begun = False
            self._withdraw()
