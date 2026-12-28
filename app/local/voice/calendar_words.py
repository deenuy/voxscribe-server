"""The words of a calendar question as they were meant (VOX-TLS-011).

What the rules get is what a recogniser heard or a person typed: with "um" and "you know" in it, the end of the wake phrase in
front, a word said twice, a day put right ("this week, sorry, next week") or a common misspelling. plain() takes those away, so
that the rules in apple_dialog.py and remind_me.py are written for the question alone. Its result is only matched, never said.

Pure: no model, no clock.
"""
from __future__ import annotations

import re

_I = re.IGNORECASE
WEEKDAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
# A stretch of time as people name it. What it means is spoken_time.py's to say.
STRETCH = (rf"(?:(?:the\s+)?(?:(?:this|next|coming|upcoming)\s+(?:week(?:end)?|month|{WEEKDAY})|rest\s+of\s+(?:the|this)\s+(?:week|month|day))"
           rf"|(?:today|tomorrow|this|{WEEKDAY})\s+(?:morning|afternoon|evening|night)|today|tonight|tomorrow|{WEEKDAY})")

_GAP = r"[\s,.;:!?-]+"
# "You know" is one only beside a pause or a day: "remind me what you know about wine" means it.
_FILLERS = re.compile(rf"[\s,.]*\b(?:u+h+|u+m+|uhm|er+m?|a+h+|h+m+)\b[\s,.]*|[\s,.]*,\s*(?:you\s+know|like)\b[\s,.]*|\byou\s+know(?:\s*[,.]+\s*|\s+(?={STRETCH}\b))", _I)
# The wake phrase, or what is left of it when the request follows in one breath, and words that only open a sentence.
_OPENS = re.compile(rf"^\s*(?:(?:(?:hey|hi|hello|ok|okay)[\s,]+)?(?:vox|box|fox|wox|wux|vocs|voks|vax){_GAP}|(?:hey|hi)[\s,]+walks{_GAP}"
                    rf"|(?:hey|hi|hello|ok|okay|so|and|also|now|well|alright|all\s+right|oh|actually){_GAP})+", _I)
_SPELLED = tuple((re.compile(wrong, _I), right) for wrong, right in (
    (r"\bcal[ae]nd[ae]r", "calendar"), (r"\b(?:up[\s-]+|a\s+)coming\b(?!\s+up\b)", "upcoming"), (r"\bap+oint+e?ment", "appointment"),
    (r"\b(?:shedule|scedule|schedual|schedul)\b", "schedule"), (r"\bremind\s+(?=(?:on|of|about)\s)", "remind me "), (r"’", "'")))
_TWICE = re.compile(rf"\b(\w+(?:\s+[\w']+){{0,4}}){_GAP}\1\b", _I)
_PUT_RIGHT = re.compile(
    rf"\b{STRETCH}\b[\s,.-]+(?:(?:no|nope|sorry|wait|actually|rather|or\s+rather|i\s+mean|i\s+meant|make\s+that|scratch\s+that|not\s+that)[\s,.-]+)+"
    rf"(?:(?:for|on)\s+)?(?P<meant>{STRETCH})\b", _I)


def plain(text: str) -> str:
    """The question without what a speaker or a recogniser added to it."""
    said = text or ""
    for wrong, right in _SPELLED:
        said = wrong.sub(right, said)
    said = _OPENS.sub("", _FILLERS.sub(" ", said))
    for rule, kept in ((_TWICE, r"\1"), (_PUT_RIGHT, r"\g<meant>")):
        while (less := rule.sub(kept, said)) != said:
            said = less
    return " ".join(said.split())


__all__ = ["STRETCH", "WEEKDAY", "plain"]
