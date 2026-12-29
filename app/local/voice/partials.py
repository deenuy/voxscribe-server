"""What a recognizer has written so far against what it writes next: whether a reply that was begun early still fits, and
whether a partial is steady enough to stand in for the final text. Pure."""
from __future__ import annotations

import re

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
