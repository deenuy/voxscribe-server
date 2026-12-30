"""Plain code after the model has written: what of a reply may be said.

    identity(...)   the first line for "who am I?", "do you know me?", "what's my name?". Code writes it, so it is there each time and at once
    fine(...)       whether a reply about the person says only what is known of them; empty, or a code for what is wrong
    tidy / stream   questions, repeats, the name and "I'm here" in keeping with the plan; `stream` sentence by sentence, for the voice
    copied(...)     whether a reply is one of the examples and nothing of its own
    passed(...)     what code wrote stands as it is and is only remembered
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator

from app.local import assembled
from app.local.companion.planner import DISTRESS, Plan
from app.local.companion.state import NAME_EVERY, State, grams, on, sentences, state

_I = re.IGNORECASE
MOST = 3                        # sentences of a reply that is only talk
# All of them hold the name, what they are to Vox, and that Vox is their companion.
LINES = ("You're {name}, my {rel}, and I'm your companion.", "{name}. My {rel}. And I'm your companion.", "That's easy: you're {name}, my {rel}, and I'm your companion.",
         "You're my {rel}, {name}, and I'm your companion.", "{name}, obviously. You're my {rel} and I'm your companion.")
BARE = ("You're {name}, and I'm your companion.", "{name}, of course. And I'm your companion.")

_HERE = re.compile(r"\bi(?:'m| am) (?:right |always |still )?(?:here|around)\b(?: (?:for you|if|to help|to listen|whenever|when))?|\bi(?:'ve| have) got you\b|\byou're not alone\b|\bhelp you through\b", _I)
# "Do you want to talk, or should we ...?": the first half is the question.
_EITHER = re.compile(r"^(?P<first>.{12,}?),? or (?:should|would|shall|do|are|is|maybe|perhaps|just|we|i|rather|switch|talk|take|keep|try|something|let)\b.*\?$", _I)
_TENDER = re.compile(r"\b(?:fat|ugly|bald|weight|wrinkl\w*|your (?:wife|husband|mom|mum|mother|dad|father|kids?|family|accent|religion|faith|country|salary|bank account|debts?)|broke|poor|rich|therap\w+|diagnos\w+|pray\w*|church|temple|mosque|(?:the )?only (?:guy|girl|man|woman)|dude|bro|sis)\b", _I)
_DENIES = re.compile(r"\b(?:i )?(?:don't|do not|can't|cannot|couldn't|could not) (?:actually |really |currently )?(?:know|have|find|see|tell|recall|identify)\b[^.?!]{0,60}\b(?:your name|who you are|(?:details|information|anything|data|much) about you|personal (?:information|details))\b", _I)
_INSIDE = re.compile(r"\b(?:texts?|passages?|documents?|databases?|context|prompts?|provided|sources?|facts?|according to|instructions?|profile says|records?|on file|notes?)\b", _I)
_ADMITS = re.compile(r"\b(?:haven't|have not|didn't|did not|never|not yet|don't know|do not know|no idea|no clue)\b", _I)
_FIGURE = re.compile(r"\d+(?:[.,]\d+)*")
_COUNT = re.compile(r"\b(?:ten|eleven|twelve|thirteen|fifteen|twenty|thirty|forty|fifty|hundred|decades?)\b", _I)
_ORDINARY = frozenset("""i i'm i'd i'll i've vox ai you you're your you've and but so well hey hi of the a an it it's that that's what when where who how today yesterday tomorrow
    monday tuesday wednesday thursday friday saturday sunday morning afternoon evening tonight then after before earlier now also or not no yes ok okay sure course right""".split())
_STOP = frozenset("the and for with that this your you're you are was were have has had from into about what when where which who how why not but our out own too very just been being than then them they their there here also only more most some such can will would could should did does done over".split())


def denies(text: str) -> bool:
    return _DENIES.search(text.replace("’", "'")) is not None


def identity(name: str, relationship: str) -> str:
    """The line itself, another one each time."""
    s, rel = state(), re.sub(r"^(?:my|your|a|the)\s+", "", relationship.strip().rstrip("."), flags=_I)
    pool = LINES if rel else BARE
    n = next((i for i in range(len(pool)) if i not in s.lines), 0)
    s.lines.append(n)
    return pool[n].format(name=name, rel=rel)


def _terms(text: str) -> list[str]:
    return [w[:6] for w in re.findall(r"[a-z']+", text.casefold()) if len(w) > 3 and w not in _STOP]


def fine(reply: str, *, known: str, asked: str, name: str, most: int, named: bool = False, joking: bool = False) -> str:
    """`known`: everything the reply may rest on. `named`: it has to say who they are. `joking`: it may exaggerate, but still with no name or figure of its own."""
    said, all_known = reply.replace("’", "'"), f"{known} {asked}"
    parts = sentences(said)
    if not parts or len(parts) > most:
        return "length"
    if name and denies(said):
        return "denies"
    if _INSIDE.search(said) and not _INSIDE.search(asked):
        return "inside"
    if re.search(r"\[\d+\]|https?://|^\s*[-*•]", said, re.M):
        return "form"
    if named and name and name.casefold() not in said.casefold():
        return "no_name"
    if _TENDER.search(said) and not _TENDER.search(all_known):
        return "tender"
    if any(f not in all_known.replace(",", "") for f in _FIGURE.findall(said.replace(",", ""))) or any(m[0].casefold() not in all_known.casefold() for m in _COUNT.finditer(said)):
        return "figure"
    there, terms = set(re.findall(r"[\w'-]+", all_known.casefold())), set(_terms(all_known))
    for part in parts:
        for w in re.findall(r"[\w'-]+", part)[1:]:
            if w[:1].isupper() and (plain := w.casefold().removesuffix("'s")) not in there and plain not in _ORDINARY:
                return "name"
        own = _terms(part)
        claims = re.search(r"\b(?:you're|you are|you've|you have|you like|you love|you enjoy|you work|you live)\b", part, _I) and not part.endswith("?")
        if claims and not joking and not _ADMITS.search(part) and len(own) >= 4 and sum(w in terms for w in own) < 0.34 * len(own):
            return "not_told"
    return ""


def copied(reply: str, like: tuple[str, ...]) -> bool:
    mine = grams(reply)
    return bool(mine) and any(len(mine & theirs) >= 0.5 * min(len(mine), len(theirs)) for x in like if (theirs := grams(x)))


def _no_name(sentence: str, name: str) -> str:
    """Without the name where it only addresses them."""
    who = re.escape(name)
    out = re.sub(rf",\s*{who}(?=\s*[,.!?]|$)", "", sentence)
    return re.sub(rf"^{who},\s+(\w)", lambda m: m[1].upper(), out)


class _Said:
    """One reply while it is given."""

    def __init__(self, plan: Plan | None) -> None:
        self.plan, self.out, self.asked, self.named = plan, [], False, False

    def take(self, sentence: str) -> str | None:
        p, s, text = self.plan, state(), " ".join(sentence.split())
        if p is None or not text:
            return text or None
        if len(self.out) >= MOST:
            return None
        if text.endswith("?"):
            if (m := _EITHER.match(text)) is not None:
                text = f"{m['first'].rstrip(' ,')}?"
            if (self.asked or not p.question) and self.out:
                return None
        if self.out and (grams(text) & set(s.phrases) or _HERE.search(text) and not p.here or _TENDER.search(text) and p.situation != DISTRESS):
            return None
        if p.called and p.called in text and (self.named or not p.name):
            text = _no_name(text, p.called)
        self.asked |= text.endswith("?")
        self.named |= bool(p.called) and p.called in text
        self.out.append(text)
        return text

    def end(self) -> str:
        reply = " ".join(self.out)
        _remember(reply, self.plan.called if self.plan is not None else "")
        return reply


def _remember(reply: str, called: str = "") -> None:
    if not reply:
        return
    s: State = state()
    s.questions = s.questions + 1 if reply.rstrip().endswith("?") else 0
    s.phrases.extend(grams(reply))
    s.openers.append(" ".join(reply.split()[:3]).rstrip(".,!?"))
    s.here |= _HERE.search(reply) is not None
    s.since_name = 1 if called and called in reply else s.since_name + 1


def tidy(reply: str, plan: Plan) -> str:
    said = _Said(plan)
    for sentence in sentences(reply):
        said.take(sentence)
    return said.end()


async def stream(parts: AsyncIterator[str], plan: Plan | None) -> AsyncIterator[str]:
    """`plan` None: code wrote it. It is given as it stands, and only remembered."""
    said = _Said(plan)
    try:
        async for sentence in parts:
            if plan is None:
                said.out.append(sentence)
                yield sentence
            elif (kept := said.take(sentence)) is not None:
                yield kept
    finally:
        said.end()


def passed(reply: str, called: str = "") -> None:
    _remember(reply, called)


def addressed(app, line: str, name: str) -> str:
    """A line that code wrote, with their name in front when it is time for it, and the hours as one says them."""
    line = re.sub(r"\b(\d{1,2}):(\d\d)\b", lambda m: f"{(int(m[1]) + 11) % 12 + 1}{'' if m[2] == '00' else ':' + m[2]} {'AM' if int(m[1]) < 12 else 'PM'}", line)
    if on(app) and name and state().since_name >= NAME_EVERY and name not in line and re.match(r"You |Your |Nothing ", line):
        line = f"{name}, {line[0].lower()}{line[1:]}"
        state().since_name = 0
    return line


def hour_of(app) -> str:
    return assembled.part_of_day(assembled.now_of(app))
