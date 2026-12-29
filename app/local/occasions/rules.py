"""Is this entry an interview the person is going to (VOX-JDG-002)? By rule, in this order:

    1  what the person said about it or its series
    2  a calendar they named for it
    3  words that point the other way: maybe
    4  words that name one: certain

"Maybe" is asked once in the app. The words are lists a person can read; `WORDS` is what a screen shows.
"""
from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

INTERVIEW, APPOINTMENT = "interview", "appointment"
CERTAIN, MAYBE = "certain", "maybe"
BY_PERSON, BY_CALENDAR, BY_WORD, OTHER_WAY, NO_RULE = "person", "calendar", "word", "other_way", "none"

WORDS = ("interview", "phone screen", "screening call", "hiring manager", "final round")
# Interviews somebody else has, that the person leads, or that are not one yet.
UNSURE = ("interviews", "interviewing", "interviewer", "interview candidates", "candidate", "panel for", "debrief", "mock interview",
          "interview prep", "interview training", "interview feedback", "onsite", "on-site")


def _any(words: Collection[str]) -> re.Pattern:
    return re.compile(r"\b(?:" + "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in words) + r")\b", re.IGNORECASE)


_NAMES_ONE, _UNSURE, _ABOUT = _any(WORDS), _any(UNSURE), re.compile(r"\binterview|\bon-?site\b|\bscreen", re.IGNORECASE)


@dataclass(frozen=True)
class Verdict:
    kind: str
    sure: str
    rule: str


def judge(title: str, calendar: str, *, said: bool | None, calendars: Collection[str] = ()) -> Verdict:
    """`said`: the person's own word for this entry or its series, or None."""
    if said is not None:
        return Verdict(INTERVIEW if said else APPOINTMENT, CERTAIN, BY_PERSON)
    if calendar and calendar.casefold() in {c.casefold() for c in calendars}:
        return Verdict(INTERVIEW, CERTAIN, BY_CALENDAR)
    if _UNSURE.search(title) and _ABOUT.search(title):
        return Verdict(INTERVIEW, MAYBE, OTHER_WAY)
    if _NAMES_ONE.search(title):
        return Verdict(INTERVIEW, CERTAIN, BY_WORD)
    return Verdict(APPOINTMENT, CERTAIN, NO_RULE)


