"""When memory is asked, and what is close enough to be given (VOX-AGT-023 items 1 to 3). Pure: no model.

    decide(text)            look or not, and by which rule. Not looking is for what surely needs nothing: a
                            greeting, a control, the clock, a sum, a plain fact about the world. Each of those
                            is matched as a whole sentence, so a name or any other word in it makes the engine look
    close_enough(...)       whether one found item may be given. Looking costs milliseconds and a wrong item
                            spoils the answer, so this is where the engine is strict

The limits were chosen on the `tune` half of evals/memory/cases.json, with nomic-embed-text.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

GREETING, CONTROL, CLOCK, SUM, GENERAL = "greeting", "control", "clock", "sum", "general"
PERSONAL, UNSURE = "personal", "unsure"
ASKED = "asked"                 # a question about memory itself, answered from the records (recall.py)

# How close in meaning an item has to be, 0 to 1.
NEAR_WHEN_PERSONAL = 0.48
NEAR_OTHERWISE = 0.70
BEHIND_THE_BEST = 0.10          # an item this much further away than the closest one is left out
# Which share of the question's telling words an item has to hold when nothing says that the question is
# about the person: more than half, so that "the capital of France" is not answered with a sister in France.
WORDS_OTHERWISE = 0.5

# Words that say nothing about what a turn is about, as the database's stemmer writes them.
COMMON = frozenset({
    "abl", "actual", "also", "alway", "anoth", "anyth", "ask", "back", "best", "big", "call", "came", "come", "could",
    "check", "day", "differ", "draft", "explain", "even", "ever", "everi", "find", "first", "get", "give", "go", "good", "got", "great", "happen",
    "help", "hey", "keep", "kind", "know", "last", "let", "like", "littl", "long", "look", "lot", "made", "make", "mani",
    "may", "mean", "much", "need", "never", "new", "next", "nice", "now", "ok", "okay", "old", "one", "peopl", "pleas",
    "put", "realli", "rememb", "right", "said", "say", "see", "show", "someth", "start", "still", "sure", "take", "talk",
    "tell", "thank", "thing", "think", "time", "today", "tomorrow", "tonight", "tri", "two", "us", "use", "vox", "want",
    "way", "week", "well", "whi", "work", "would", "write", "year", "yes", "yesterday"})

_VOX = r"(?:(?:hey |ok |okay )?vox)"
_BEFORE, _AFTER = rf"^(?:{_VOX}[\s,]+)?(?:please[\s,]+)?", rf"(?:[\s,]+(?:please|{_VOX}))*[\s.!?]*$"
_NUMBER = (r"(?:\d[\d.,]*|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty"
           r"|a hundred|hundred|half)")
_SKIPPED = tuple((rule, re.compile(f"{_BEFORE}(?:{words}){_AFTER}", re.IGNORECASE)) for rule, words in (
    (GREETING, r"(?:hello|hi|hey)(?: there| again)?|good (?:morning|afternoon|evening|night)|how are you(?: doing)?(?: today)?"
               r"|(?:thanks|thank you)(?: very much| a lot| so much)?(?:[\s,.]+that's all)?|bye|goodbye|see you(?: later)?"),
    (CONTROL, r"(?:speak |talk |go )?(?:a (?:bit|little) )?(?:slower|faster|louder|quieter)|say that again|repeat that|stop|wait"
              r"|hold on|(?:keep it|be) (?:brief|short)|never ?mind"),
    (CLOCK, r"what(?:'s| is) the (?:time|date)(?: (?:now|today))?|what time is it(?: now)?|what day is it(?: today)?"),
    (SUM, rf"(?:what(?:'s| is)|how much is|work out|calculate) {_NUMBER}(?:\s*(?:percent of|%\s*of|plus|minus|times|divided by"
          rf"|over|and|[-+*/x])\s*{_NUMBER})+"),
))
# A plain fact about the world. Only when nothing in it is about the person.
_GENERAL = re.compile(
    rf"{_BEFORE}(?:(?:what|which)(?:'s| is| are| was) the (?:capital|population|currency|(?:boiling|melting|freezing) point"
    r"|(?:larg|bigg|small|tall|high|long|deep|old|fast)est)\b"
    r"|who (?:wrote|painted|invented|discovered|composed|built|directed)\b|what does \w+ mean\b"
    # a question about a kind of thing and not about one of them: "what is a passport", "how do bees make honey"
    r"|what (?:is|are) an? \w+|what does an? \w+ \w+|what do (?!you\b|they\b)\w+s \w+"
    r"|how (?:do|are) (?!you\b|they\b)(?:\w+ )?\w+s \w+|how does an? \w+ \w+|how is \w+ \w+ made|why (?:do|are) (?!you\b|they\b)\w+s? \w+"
    r"|how do you (?:spell|pronounce)\b|(?:how do you say|translate) .+ (?:in|into) \w+"
    r"|tell me (?:a|another) (?:joke|riddle|fun fact)|tell me something funny)", re.IGNORECASE)
_PERSON = re.compile(
    r"\b(?:i|i'm|i'd|i've|i'll|me|my|mine|myself|we|we're|we've|we'll|us|our|ours|usual|usually|normally|again|same|last time"
    r"|before|still|promised?|decided?|agreed)\b", re.IGNORECASE)
_ME_TELL = re.compile(r"\b(?:tell|give|show|sing|read) me\b", re.IGNORECASE)     # says nothing about the person


@dataclass(frozen=True)
class Decision:
    look: bool
    rule: str


def decide(text: str) -> Decision:
    said = " ".join(text.replace("’", "'").split())
    for rule, words in _SKIPPED:
        if words.match(said):
            return Decision(False, rule)
    if _PERSON.search(_ME_TELL.sub("", said)):
        return Decision(True, PERSONAL)
    return Decision(False, GENERAL) if _GENERAL.match(said) else Decision(True, UNSURE)


def telling(lexemes: Iterable[str]) -> list[str]:
    """The words of a question that say what it is about."""
    return [w for w in lexemes if w not in COMMON]


_NOBODY = frozenset({"i", "i'm", "i've", "i'd", "my", "we", "we're", "our", "the", "a", "an", "it", "it's", "this", "that", "there", "you",
                     "your", "he", "she", "they", "his", "her", "their", "when", "if", "in", "on", "at", "every", "each", "no", "not"})


def named(question: str, *, content: str, subject: str | None) -> bool:
    """Whether the question names the one the item is about: the subject of a fact, else the word that its
    sentence starts with ("Nora is allergic to peanuts"). A place in the middle of a sentence is not that."""
    if subject in (None, "note", "me"):
        subject = (content.replace("’", "'").split() or [""])[0].strip(".,:;").removesuffix("'s")
    subject = subject.casefold()
    return subject not in _NOBODY and re.search(rf"(?<!\w){re.escape(subject)}(?!\w)", question.casefold()) is not None


def close_enough(rule: str, *, words: float, near: float, best: float = 0.0, named: bool = False) -> bool:
    """`words` is the share of the question's telling words that the item holds, `near` how close the two
    are in meaning and `best` how close the closest item is; 0 for what was not measured. `named`: the
    question names the one the item is about."""
    if near and near < best - BEHIND_THE_BEST:
        return False
    if named or rule == PERSONAL and words > 0:
        return True
    if rule == PERSONAL:
        return near >= NEAR_WHEN_PERSONAL
    return words > WORDS_OTHERWISE or near >= NEAR_OTHERWISE
