"""What may be written down of an answer from Google Maps (maps.py, where.py, weather.py). By itself, so that every store can use it.

Google lets the ids of places be kept and nothing else. A spoken sentence with places begins with LEAD, so the names can be left out by
rule. Any other sentence of Google's is marked when it is made (`mark`), held in memory for an hour, and replaced wherever it is stored.
"""
from __future__ import annotations

import re
import time

LEAD = "On Google Maps I found "
KEPT = "I found places on Google Maps."
_SAID = re.compile(re.escape(LEAD.strip()) + r"\b.*?(?:\.(?=\s|$)|$)", re.S)
_HOUR, _LEAST = 3600.0, 12
_MARKED: dict[str, tuple[str, float]] = {}      # a sentence -> (what is written down for it, when it was made)


def mark(sentence: str, instead: str) -> None:
    now = time.monotonic()
    for old in [s for s, (_, at) in _MARKED.items() if now - at > _HOUR]:
        del _MARKED[old]
    _MARKED[sentence] = (instead, now)


def unsaid(text: str | None) -> str | None:
    """What was said, without what is Google's: for whoever writes it down. Also of a sentence that was cut short at the end."""
    if not text:
        return text
    if LEAD.strip() in text:
        text = _SAID.sub(KEPT, text)
    for sentence, (instead, _) in list(_MARKED.items()):
        if sentence in text:
            text = text.replace(sentence, instead)
            continue
        cut = next((n for n in range(min(len(sentence) - 1, len(text)), _LEAST, -1) if text.endswith(sentence[:n])), 0)
        if cut:
            text = text[:-cut] + instead
    return text
