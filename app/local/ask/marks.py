"""Finding a passage again on its page, without having kept its text.

A source keeps a digest of the passage's first and last words. When it is opened, the page is read again and the
place whose words have those digests is marked. Bookhound's reader does the same with the words themselves.
"""
from __future__ import annotations

import re
from hashlib import sha256

WORDS = 8


def _digest(words: list[str]) -> str:
    bare = (re.sub(r"^\W+|\W+$", "", w).casefold() for w in words)
    return sha256(" ".join(bare).encode()).hexdigest()[:16]


def marks(text: str, *, cut: bool = False) -> list[str] | None:
    words = text.split()
    if cut:
        words = words[:-1]          # the last one may be half a word
    return [_digest(words[:WORDS]), _digest(words[-WORDS:])] if len(words) >= WORDS else None


def find(page: str, mark: list[str] | None) -> tuple[int, int] | None:
    """Where the passage begins and ends on the page. None: it is not there as it was."""
    if not mark or len(mark) != 2:
        return None
    spots = list(re.finditer(r"\S+", page))
    words = [m.group() for m in spots]
    begin = None
    for i in range(len(words) - WORDS + 1):
        here = _digest(words[i:i + WORDS])
        if begin is None and here == mark[0]:
            begin = spots[i].start()
        if begin is not None and here == mark[1]:
            return begin, spots[i + WORDS - 1].end()
    return None
