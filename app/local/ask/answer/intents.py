"""Which kind of question is shown with which blocks, and which kind needs a source that is not there (VOX-ANS-003). The one place for both.

    INTENTS             intent -> the blocks that an answer has to have, and those that it may have. The tests and the comparison read it (evals/voxscribe_ab)
    of(question, ...)   the intent, by rule
    away(question)      the areas a question is about for which VoxScribe has no source: they are named, and nothing else is read in their place
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.local.ask import rules

_I = re.IGNORECASE


@dataclass(frozen=True)
class Intent:
    must: tuple[str, ...]       # one of each of these; a|b: either
    may: tuple[str, ...] = ()


INTENTS = {
    "day_overview": Intent(("summary", "agenda|list"), ("abstain",)),
    "schedule_query": Intent(("summary",), ("agenda", "event_card")),
    "free_time": Intent(("summary", "free_slots"), ("agenda",)),
    "list_query": Intent(("summary",), ("list",)),
    "missing_access": Intent(("abstain",)),
    "book_question": Intent(("markdown",), ("list", "agenda")),
    "other": Intent((), ("markdown", "list", "agenda", "abstain")),
}

# What a person asks of an area. Not a word about it in a note or a meeting: "what did the email in the recording say" is about the recording.
_KEPT = re.compile(r"\b(?:recordings?|meetings?|notes?|transcripts?|documents?|files?|books?|ideas?|projects?|calls?)\b", _I)
_AREAS = {
    "email": re.compile(r"\b(?:my|the)\s+(?:\w+\s+)?(?:inbox|mailbox|mails?|e-?mails?|gmail)\b|\b(?:new|unread|urgent|important|any|recent)\s+(?:\w+\s+)?(?:e-?mails?|mails?)\b|\bin\s+(?:my\s+)?gmail\b|\bdid\s+\w+\s+(?:e-?mail|write\s+to)\s+me\b"
                        r"|\b(?:has|have|did)\s+(?:\w+\s+){1,4}?(?:(?:written|write|got(?:ten)?|get)\s+back|replied|reply|answered\s+me|e-?mailed)\b", _I),
    "your health data": re.compile(r"\b(?:my|did\s+i|have\s+i|how\s+(?:well|much|long)\s+(?:did|have)\s+i)\s+(?:\w+\s+){0,3}?(?:sleep|slept|steps?|walk(?:ed)?|heart\s+rate|resting\s+(?:hr|heart\s+rate)|hrv|weight|workouts?|blood\s+pressure|calories)\b", _I),
    "your bank": re.compile(r"\bmy\s+(?:\w+\s+)?(?:bank|balance|account\s+balance|savings|spending|credit\s+card|transactions?)\b|\bhow\s+much\s+(?:money\s+)?(?:did|have)\s+i\s+(?:spen[dt]|got|left)\b", _I),
    "your daily habits": re.compile(r"\b(?:did|have)\s+i\s+(?:keep|kept|stick|stuck|do|done|follow(?:ed)?)\b[^.?!]{0,40}\b(?:routine|habits?|streak)\b|\bmy\s+(?:\w+\s+)?(?:streak|habits?)\b", _I),
    "your job applications": re.compile(r"\bmy\s+(?:job\s+)?applications?\b|\bmy\s+(?:job|application)\s+pipeline\b", _I),
}


def away(question: str, sources: Sequence[str] = ()) -> list[str]:
    """The names of the areas, as a sentence uses them. `sources`: the ids that are there; a mail connector speaks for itself."""
    if _KEPT.search(question):
        return []
    here = any("mail" in s for s in sources)
    # The to-do app Things has an inbox of its own, which the word alone does not mean.
    return [name for name, words in _AREAS.items() if words.search(question) and not (name == "email" and (here or re.search(r"\bthings\b|\bto-?dos?\b", question, _I)))]


def only_that(question: str) -> bool:
    """Whether nothing else is asked: no day, and no list that can be read. "What is on my calendar and in my mail?" asks for both."""
    rest = question
    for words in _AREAS.values():
        rest = words.sub(" ", rest)
    return rules.day(question) is None and not re.search(r"\b(?:calendar|schedule|agenda|reminders?|to-?dos?|promises?|weather|library)\b", rest, _I)


def of(question: str, kinds: Sequence[str] = (), *, answered: bool = True) -> str:
    """By rule, from the question and the kinds of places that were read."""
    if not answered:
        return "missing_access" if away(question) else "other"
    if rules.day(question):
        return "day_overview"
    if "calendar" in kinds:
        return "free_time" if re.search(r"\b(?:free|available|availability|slots?|gaps?)\b", question, _I) else "schedule_query"
    if kinds and set(kinds) <= {"reminders", "apple_reminders", "todos", "promises"}:
        return "list_query"
    return "book_question" if set(kinds) & {"book", "library"} else "other"


def fits(intent: str, blocks: Sequence[dict]) -> bool:
    """Whether an answer has what its intent needs and nothing that it may not have."""
    want, have = INTENTS[intent], [b["type"] for b in blocks]
    return all(any(x in have for x in one.split("|")) for one in want.must) and set(have) <= {x for one in want.must for x in one.split("|")} | set(want.may)
