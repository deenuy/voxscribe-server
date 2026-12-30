"""Plain code after the model has written: what of a reply may be said.

    identity(...)   a line for "who am I?", "do you know me?", "what's my name?", for the voice at once and for a reply that may not be said
    fine(...)       whether a reply about the person says only what is known of them; empty, or a code for what is wrong
    tidy / stream   questions, repeats, the name and "I'm here" in keeping with the plan; `stream` sentence by sentence, for the voice
    copied(...)     whether a reply is one of the examples and nothing of its own
    passed(...)     what code wrote stands as it is and is only remembered
"""
from __future__ import annotations

import random
import re
from collections.abc import AsyncIterator

from app.local import assembled, dashes
from app.local.companion import examples
from app.local.companion.planner import DISTRESS, GOOD, PLAY, Plan
from app.local.companion.state import NAME_EVERY, State, grams, on, sentences, state

_I = re.IGNORECASE
MOST = 3                        # sentences of a reply that is only talk
SHORT = 2                       # ... to good news, and to a joke: a third one spoils it
_NAMES = re.compile(r"(?<=[a-z,;:] )[A-Z][A-Za-z]{2,}")      # not at the beginning of a sentence
_INSIDES = re.compile(r"\bmy (?:circuits|wires|processors?|algorithms?|code|servers?|sensors)\b", re.I)
# Who they are, said by code: at once, and never wrong. A small model that was asked for wit here was odd more often than funny. One of many
# each time, and none twice in a conversation.
LINES = ("You're {name}, my {rel}, and I'm your companion.", "{name}. My {rel}, and I'm the sidekick.", "That's easy. You're {name}, my {rel}.", "You're my {rel}, {name}. I'm the small one with the ears for detail.",
         "{name}, obviously. My {rel}, whether you like it or not.", "You're {name}. I'm your companion, and we go way back. Well, a few days.", "{name}, my {rel}. I'd recognise that typing anywhere.",
         "You're {name}, and I'm your sidekick. Best job on this desktop.")
BARE = ("You're {name}, and I'm your companion.", "{name}, of course. I'm your sidekick, remember?", "You're {name}. And I'm the one who never forgets it.")
AGAIN = ("Again? You're {name}. I haven't forgotten in the last ten seconds.", "Still {name}. Still not a trick question.", "{name}. Same as a minute ago, I checked twice.", "Is this a test, {name}? Because I'm passing.",
         "{name}, last I looked. Did something change?", "{name}. You know, most people write it on a sticky note.", "It's {name}. Ask me something hard for once.", "{name}, and yes, I'll still know tomorrow.")
AGAIN_NAMELESS = ("Of course I do. You're testing me again, aren't you?", "Better than most people know their own phone number.", "I do. I even know what you'll ask next.", "Same person as a minute ago, as far as I can tell.",
                  "Yes. Should I be worried that you keep checking?", "I do, and I'm a little hurt you had to ask.", "Know you? I practically live on your desktop.", "Very well. Next you'll ask me your name.")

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


_PLAIN = frozenset(w[:6] for w in "sounds rough want talk what wore worst that's yeah anyone evening afternoon quiet easy sorry right here take time tell much little mean said again back calls meetings long done good great first really something still another everything happened need part hours".split())


def denies(text: str) -> bool:
    return _DENIES.search(text.replace("’", "'")) is not None


def identity(name: str, relationship: str, *, again: bool = False, named: bool = True) -> str:
    """A line for who they are, another one each time. `again`: they asked before in this conversation, so the repeat is taken up and nothing is
    said twice. `named`: they asked for their name."""
    s, rel = state(), re.sub(r"^(?:my|your|a|the)\s+", "", relationship.strip().rstrip("."), flags=_I)
    pool = (AGAIN if named else AGAIN_NAMELESS) if again else LINES if rel else BARE
    line = random.choice([x for x in pool if x not in s.lines] or list(pool))
    s.lines.append(line)
    return line.format(name=name, rel=rel)


_BOND = re.compile(r"\b(?:friend|buddy|pal|companion|sidekick|partner in crime|mate|my (?:favou?rite )?(?:human|person))\b", _I)


def bonded(reply: str) -> bool:
    """Whether it says, in whatever words, what the two are to each other."""
    return _BOND.search(reply) is not None


def misnamed(reply: str, name: str) -> bool:
    return any(m[1].casefold() != name.casefold() for m in re.finditer(r"\b(?:[Yy]ou're|[Yy]ou are|[Yy]our name is) ([A-Z][a-z]+)\b", reply.replace("\u2019", "'")))


def repeats(reply: str) -> bool:
    """Whether it is nearly what was said lately."""
    mine = grams(reply)
    return bool(mine) and len(mine & set(state().phrases)) > 0.35 * len(mine)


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


def borrowed(reply: str, like: tuple[str, ...], known: str) -> bool:
    """Whether the reply took something out of the examples as if it were the person's: two words of theirs that nothing else holds."""
    theirs = set(_terms(" ".join(like))) - set(_terms(known)) - _PLAIN
    return len(theirs & set(_terms(reply))) >= 3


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
        text = dashes.plain(text)
        if len(self.out) >= (SHORT if p.situation in (GOOD, PLAY) else MOST) or self.out and _INSIDES.search(text):
            return None
        if p.situation == GOOD and any(w.casefold() not in p.heard.casefold() and w != p.called for w in _NAMES.findall(text)):
            return None         # "I got the job!" is not a job at one of their own projects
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

    def rest(self) -> str | None:
        """Good news of which nothing was left to say: a line that claims nothing."""
        if self.plan is None or self.out or self.plan.situation != GOOD:
            return None
        self.out.append(random.choice(examples.POOL["good_news"]))
        return self.out[0]

    def end(self) -> str:
        reply = " ".join(self.out)
        _remember(reply, self.plan.called if self.plan is not None else "")
        return reply


def _remember(reply: str, called: str = "") -> None:
    if not reply:
        return
    s: State = state()
    s.questions = s.questions + 1 if reply.rstrip().endswith("?") or re.search(r"(?:^|[.!] )tell me\b", reply, _I) else 0       # "tell me what happened" asks too
    s.phrases.extend(grams(reply))
    s.used |= {w.casefold() for w in re.findall(r"(?<=\s)[A-Z][\w-]{3,}", reply)}
    s.openers.append(" ".join(reply.split()[:3]).rstrip(".,!?"))
    s.here |= _HERE.search(reply) is not None
    s.since_name = 1 if called and called in reply else s.since_name + 1


def tidy(reply: str, plan: Plan) -> str:
    said = _Said(plan)
    for sentence in sentences(reply):
        said.take(sentence)
    said.rest()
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
        if (line := said.rest()) is not None:
            yield line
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
