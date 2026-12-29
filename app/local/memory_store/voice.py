""""Remember that ..." and "forget that ..." in a turn (VOX-AGT-013, VOX-CTL-005): matched by rule, run
as the tools memory.remember and memory.forget, so each has its audit row and its receipt and is
answered with a scripted line that is true of what happened. No model is asked.

How this relates to app/local/voice/memory.py: that one holds what the person said in this
conversation and is gone when it ends. This one lasts, is shared with the agents and is on the Memory
screen. "Remember that ..." reaches both. How the assistant finds it again is in recall.py.

The turn router calls these through its table of local tools (app/local/turns/local_tools.py).
"""
from __future__ import annotations

import re

from app.local.memory_store import records as r
from app.local.memory_store import service
from app.local.memory_store.store import MemoryStore
from app.local.tools import builtin
from app.local.tools.runtime import ToolFailed, ToolResult

_LEAD = r"^\s*(?:(?:hey vox|ok|okay|please|and|also|so)[\s,]+)*(?:(?:can|could|will|would) you\s+)?(?:please\s+)?"
_TAIL = re.compile(r"[\s,]*(?:please|okay|thanks|thank you)?[\s.!]*$", re.IGNORECASE)
_REMEMBER = re.compile(_LEAD + r"remember\s+(?:that\s+(?!time\b|day\b|one\b|night\b|when\b)|(?=(?:my|our)\b[^?]*"
                               r"\b(?:is|are|was|were|has|have|lives?|likes?|prefers?|works?)\b))(?P<what>.+)$",
                       re.IGNORECASE | re.DOTALL)
_FORGET = re.compile(_LEAD + r"forget\s+(?:that|what i (?:said|told you) about)\s+(?P<what>.+)$",
                     re.IGNORECASE | re.DOTALL)

# The facts of which a person has one at a time, so that a new one replaces the old. Anything else is
# kept beside what is there: "my sister is tall" does not replace "my sister is a nurse".
_SINGLE = (
    re.compile(r"^(?P<subject>.{1,80}?)\s+(?:now\s+)?(?P<predicate>lives? in)\s+\S", re.IGNORECASE),
    re.compile(r"^(?P<subject>(?:my|our)\s.{0,80}?)\s*\b(?P<predicate>name|birthday|address|favou?rite \w+|shoe size)"
               r"\s+is\s+\S", re.IGNORECASE),
)


_LETTERS = str.maketrans("0123456789", "ghijklmnop")


def _what(match: re.Match[str] | None) -> dict | None:
    if match is None:
        return None
    what = _TAIL.sub("", match.group("what")).strip()
    # One word names nothing ("forget that, please"), and a question asks.
    if len(what.split()) < 2 or what.endswith("?") or len(what) > builtin.MAX_REMEMBERED:
        return None
    return {"what": " ".join(what.split())}


def match_remember(text: str) -> dict | None:
    """The arguments of memory.remember, or None when these are not its words."""
    return _what(_REMEMBER.match(text))


def match_forget(text: str) -> dict | None:
    """The arguments of memory.forget. "Forget it" and "forget that" are not: they cancel."""
    return _what(_FORGET.match(text))


def fact_of(what: str) -> tuple[str, str]:
    for pattern in _SINGLE:
        if m := pattern.match(what):
            return m.group("subject").strip() or "me", m.group("predicate").lower().replace("live in", "lives in")
    # Letters only: the scan reads this too, and a run of digits looks like a telephone number.
    return "note", r.content_hash(what)[:16].translate(_LETTERS)


async def remember(app, args: dict, ref: str | None = None) -> ToolResult:
    """`ref`: the conversation with Ask that the words were typed in, so that the person can open it again."""
    what = args["what"]
    subject, predicate = fact_of(what)
    try:
        item = await service.remember(app, r.NewItem(
            scope=r.PERSON, type=r.SEMANTIC, content=what[0].upper() + what[1:], source_kind=r.SOURCE_TURN, source_ref=ref,
            subject=subject, predicate=predicate))
    except r.MemoryRefused as exc:
        raise ToolFailed(exc.code) from None
    said = {r.QUARANTINED: builtin.REMEMBERED_WAITS, r.CONFLICT: builtin.REMEMBERED_CONFLICT}
    return ToolResult(fields={"said": said.get(item.state, builtin.REMEMBERED)}, ref=item.id)


async def forget(app, args: dict) -> ToolResult:
    """Forgets one item only when exactly one holds the words: a wrong guess could not be undone."""
    item_id = await MemoryStore.for_app(app).delete_matching(args["what"])
    if item_id is None:
        raise ToolFailed("no_single_match")
    return ToolResult(fields={}, ref=item_id)
