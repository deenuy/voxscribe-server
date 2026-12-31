"""Sentences that are not finished, whatever the recognizer puts behind them (VOX-TRN-002).

The end of a turn is judged by the pause and by the words. The recognizer writes a full stop or a question mark behind
whatever it is given: "Can you tell me?", "I was wondering.", "I would like to." So the first half of a slow question
read as finished, and was answered after the short pause. Here such words are recognised for what they are, and the
turn is held as for any unfinished sentence. It is a short list on purpose, and only the whole of what was said
counts: "tell me" is held, and "tell me about the sea" is not. A wrong guess costs a moment of waiting and no word.
"""
from __future__ import annotations

import re

_LEAD = r"(?:(?:hey|ok(?:ay)?|so|well|um+|uh+|er+m*|and|but|yes|no|actually|please)[\s,.]+|(?:hey )?vox[\s,.]+)*"
_OPENERS = re.compile(_LEAD + r"(?:" + "|".join((
    r"(?:can|could|would|will) you(?: please)?(?: (?:tell|show|give|remind|read|find|explain|send)(?: to)?(?: me)?)?(?: about)?",
    r"do you (?:know|remember|think|have)(?: if| whether)?",
    r"i was (?:just )?(?:wondering|thinking|going to ask|about to ask)(?: if| whether| about)?",
    r"i (?:just )?(?:think|guess|believe|wonder|want|need|wanted to ask)",
    r"i(?:'d| would) like(?: to)?(?: know| ask)?",
    r"i want(?: you)? to(?: know| ask)?",
    r"(?:tell|show|give|remind|send) me(?: about)?",
    r"(?:what|how|where|who|when|why)(?:'s| is| are| was| about)(?: the| my| your)?",
    r"(?:what|how|where|when|why) (?:do|does|did|can|should)(?: i| you| we| they| the)?",
    r"(?:is|are|was) there",
    r"let me (?:see|think|remember)",
)) + r")", re.IGNORECASE)
_TAIL = re.compile(r"\b(?:to|the|a|an|and|or|but|my|your|because|for|with|of|about|from|if|whether)$", re.IGNORECASE)
_QUESTION = re.compile(r"\?\s*$")
# These end no question either, whatever mark the recognizer puts behind them: "What is the capital of?", "Can you tell me the?"
_NO_END = re.compile(r"\b(?:the|a|an|and|or|but|my|your|because|if|whether|(?:the|an?|my|your) \w+ of)$", re.IGNORECASE)


def is_unfinished(text: str) -> bool:
    said = text.strip().replace("’", "'")
    if said.endswith(("...", "…", "-", "\u2014")):          # "How many d-": cut off in the middle of a word
        return True
    words = said.rstrip(" .,!?")
    if _OPENERS.fullmatch(words):
        return True
    if _NO_END.search(words):
        return True
    # "What are you looking for?" is finished, and "Set a timer for." is not.
    return bool(_TAIL.search(words)) and not _QUESTION.search(said)


def as_judged(text: str) -> str:
    """The words as the kernel's own rules should read them: an unfinished sentence without the mark that ends one."""
    return text.strip().rstrip(" .,!?…") + "," if is_unfinished(text) else text
