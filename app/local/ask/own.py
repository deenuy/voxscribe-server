"""What VoxScribe itself keeps, searched by words. Every read borrows from the tenant's pool."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.local.ask.offline import overlap, terms
from app.local.ask.tools.base import PASSAGE_CHARS, Look

# How much of the words asked for a place must have. A search by meaning always finds something, and what shares
# nothing with the question would only take a place from something that does.
SHARE = 1 / 3


# Words that say where to look or how to ask, and not what about. A text that has only these has nothing of what was asked.
_OF_THE_QUESTION = frozenset("""a about all an and any anything are as ask at be been book books by can chapter chapters could did do document documents does find for from get give had has have how i in into is it its
list look me mean mention mentioned my note notes of on or our page pages paper papers please recording recordings said say says search show some something source sources tell that the their there they this to told
was we were what when where which who whom why will with would you your""".split())


def asked_about(query: str) -> list[str]:
    """The words that a question is about. A question of nothing but the others keeps them all."""
    every = re.findall(r"[^\W_]{2,}", query)
    return [w for w in every if w.lower() not in _OF_THE_QUESTION] or every


def any_word(query: str) -> str:
    """The words for websearch_to_tsquery: any of them may match, and the rank decides."""
    return " OR ".join(asked_about(query)[:24]) or "nothing"


async def rows(look: Look, sql: str, params: Sequence | Mapping) -> list[tuple]:
    async with look.pool.connection() as conn:
        return await (await conn.execute(sql, params)).fetchall()


def fits(query: str, text: str) -> bool:
    """A part that points back is looked for with what it points to in brackets (rules.py). Half of its own words are
    enough then: "when does it start (what will the repair cost)" is answered by a line that says only when."""
    words = " ".join(asked_about(query))
    if not terms(words) or overlap(words, text) >= SHARE:
        return True
    return own_words(query, text)


def own_words(query: str, text: str) -> bool:
    part, bracket, _ = query.partition(" (")
    return bool(bracket) and overlap(" ".join(asked_about(part)), text) >= 1 / 2


def window(text: str, query: str, size: int = PASSAGE_CHARS) -> str:
    """The stretch of a long text that has most of the words asked for, from the start of a line or a sentence."""
    text = text.strip()
    if len(text) <= size:
        return text
    wanted = set(terms(query))
    starts = [0, *(m.end() for m in re.finditer(r"\n+|(?<=[.!?])\s+", text))]
    best = max(starts, key=lambda at: (len(wanted & set(terms(text[at:at + size]))), -at))
    cut = text[best:best + size]
    return cut if best + size >= len(text) else cut[: cut.rfind(" ")] if " " in cut else cut


def clock(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    return f"{s // 3600:d}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:d}:{s % 60:02d}"


def day(at) -> str:
    return f"{at:%A} {at.day} {at:%B %Y}" if at else ""
