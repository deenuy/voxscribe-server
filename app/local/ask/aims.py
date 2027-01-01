"""What kind of request it is, told by rules before anything is looked up (VOX-GOL-001).

    goal        the person says what they want to reach, or asks what Vox can do for them: offer.py
    routine     something again and again, "every morning": app/local/ask/routines/
    draft       a text to be written for them to check: draft.py
    work        long work that ends in a page: a report, requirements, a prototype, a build plan (app/local/ask/work/)
    research    facts from the web: web.py
    action      something to be done after a yes: an event, a reminder (answer/actions.py)
    lookup      everything else, as before: a question about what they keep

Looking through books and recordings for "how can you help me?" found nothing and took 19 seconds. A source is looked at only
when the kind of request needs it. A request that names a source of the person's own ("in my books") is always a lookup.
"""
from __future__ import annotations

import re

from app.local.ask.work import kinds

GOAL, ROUTINE, DRAFT, WORK, RESEARCH, ACTION, LOOKUP, TALK = "goal", "routine", "draft", "work", "research", "action", "lookup", "talk"
KINDS = (GOAL, ROUTINE, DRAFT, WORK, RESEARCH, ACTION, LOOKUP)

_I = re.IGNORECASE
_PLEASE = r"^(?:(?:please|vox|voxscribe|hey|ok|okay|yes|so|now|then|can you|could you|would you|will you|i want you to|i'd like you to|i need you to|let's|help me(?: to)?)[\s,]+)*"

_CAN_YOU = re.compile(
    r"\bhow (?:can|could|would|will|do|might) (?:you|vox|voxscribe|this) (?:\w+ )?(?:help|assist|support|solve)\b"
    r"|\bwhat(?: else| more)? (?:can|could) (?:you|vox|voxscribe) (?:do|help)\b|\bwhat else (?:you can|can you)\b|\bwhat (?:are you able|do you know how) to\b"
    r"|\bwhat are your (?:abilities|capabilities|skills)\b|\bwhere (?:do|should|can) (?:we|you|i) (?:start|begin)\b", _I)
_WANTS = re.compile(
    r"\b(?:my (?:goal|dream|aim|plan) is|i(?:'m| am) (?:looking|trying|hoping|planning|aiming|working) to|i(?:'m| am) looking for|i(?:'d| would) like to|i want to|i need to get|i hope to"
    r"|help me (?:to )?(?:find|get|become|change|move|switch|transition|prepare|plan|start|learn|reach|achieve|organi[sz]e|decide|figure|with))\b", _I)
_ABOUT_ME = re.compile(r"\b(?:i am|i'm|i have|i've|i work|i live|my)\b", _I)
_WORDS_OF_A_GOAL = 25       # with fewer words "I'm looking for the chapter on ranking" is a question

_AGAIN = (r"\b(?:every|each) (?:single )?(?:other )?(?:morning|day|weekday|evening|night|week|weekend|(?:mon|tues|wednes|thurs|fri|satur|sun)day)s?\b"
          r"|\b(?:daily|weekly|once a (?:day|week)|on weekdays)\b")
AGAIN = re.compile(_AGAIN, _I)
_BRING = re.compile(r"\b(?:send|give|show|bring|tell|find|get|check|search|look|alert|notify|update|set up|watch|collect|summari[sz]e|list|keep me|let me know|roundup|digest|alerts?)\b", _I)
_REMIND = re.compile(r"\bremind(?:er|ers)?\b|\bwake me\b|\btimer\b|\balarm\b", _I)

_DRAFT = re.compile(_PLEASE + r"(?:draft|write|rewrite|rework|reword|polish|compose|tighten|shorten|improve|turn .{3,80} into|prepare (?:a|an|my) (?:pitch|letter|text|note|profile|summary|bio))\b", _I)
_NO_DRAFT = re.compile(r"\b(?:reminders?|timers?|calendar|to-?dos?|things|code|function|script)\b", _I)

_RESEARCH = re.compile(
    _PLEASE + r"(?:research|look into|investigate|google|look up|find out|read up on|find (?:me )?(?:\w+ ){0,4}?(?:startups?|compan(?:y|ies)|jobs?|roles?|openings?|positions?|flights?|hotels?|apartments?"
    r"|restaurants?|events near|courses?|grants?|investors?|news|prices?|websites?)|build (?:me )?(?:a |my )?(?:target )?list of|compare (?:the )?(?:cost|costs|price|prices|pay|salar\w+|visa\w*|cit\w+)"
    r"|compare .{2,60} (?:pay|costs?|salar\w+|prices?|rents?|taxes|visas?))\b"
    r"|\b(?:on|from|search|in) the (?:web|internet)\b|\bonline\b[?.!]*$|\bup online\b", _I)


def researches(text: str) -> bool:
    """Whether the words ask for research by themselves: "find me startups in Lisbon", "compare the rents of two cities"."""
    return _RESEARCH.search(" ".join(text.replace("’", "'").split())) is not None


def of(text: str, *, names_own: bool = False, thread_has_goal: bool = False) -> str:
    """`names_own`: the words name a source of the person's own (survey.named)."""
    said = " ".join(text.replace("’", "'").split())
    if AGAIN.search(said) and _BRING.search(said) and not _REMIND.search(said):
        return ROUTINE
    if names_own:
        return LOOKUP
    if kinds.of(said) is not None or kinds.changes(said):
        return WORK
    if _DRAFT.search(said) and not _NO_DRAFT.search(said):
        return DRAFT
    if _RESEARCH.search(said):
        return RESEARCH
    if _CAN_YOU.search(said) and (thread_has_goal or _ABOUT_ME.search(said) or len(said.split()) <= 14):
        return GOAL
    if _WANTS.search(said) and _ABOUT_ME.search(said) and len(said.split()) >= _WORDS_OF_A_GOAL:
        return GOAL
    return LOOKUP
