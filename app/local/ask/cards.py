"""A question back, with options to press (VOX-GOL-003). It is kept with the answer it stands under.

    {question, detail, options: [{key, text, act}], chosen, dismissed}

`act` says what an option does. It never goes to the page and is read from the row when an option is pressed, so nobody can
send one of their own. Pressed once, a card is answered. The person may also write an answer, which leaves the card as it is.
"""
from __future__ import annotations

from collections.abc import Sequence

KEYS = "ABCDEF"
OPTION_CHARS, QUESTION_CHARS = 120, 240


def make(question: str, options: Sequence[tuple[str, dict]], *, detail: str = "") -> dict | None:
    """`options`: (what the person says by pressing it, what it does). None when there is nothing to choose."""
    if not options:
        return None
    return {"question": question[:QUESTION_CHARS], "detail": detail, "chosen": None, "dismissed": False,
            "options": [{"key": k, "text": text[:OPTION_CHARS], "act": act} for k, (text, act) in zip(KEYS, options, strict=False)]}


def shown(card: dict | None) -> dict | None:
    """As the page gets it."""
    if not card:
        return None
    return {**card, "options": [{"key": o["key"], "text": o["text"], "no": o["act"].get("kind") == "no"} for o in card["options"]]}


def option(card: dict | None, key: str) -> dict | None:
    return next((o for o in (card or {}).get("options", ()) if o["key"] == key), None)
