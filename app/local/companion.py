"""How Vox answers as a companion, one way for the chat, the small chat and the voice (VOX-PSN-010).

    plan(app, text) -> Plan     what kind of moment this is and what suits it: a move, whether a question may be asked, whether the name and
                                "I'm here" may be said. Chosen by rule from the words and from what was said before; no model is asked
    Plan.note()                 the same for whoever writes the reply, with two or three examples of the manner
    tidy(app, reply, plan)      a written reply that keeps the plan. stream(...) the same for a spoken one, sentence by sentence
    passed(app, reply)          a reply that code wrote: only what it asked and said is remembered

The state is one for each person and holds for two hours, in the engine's memory alone: it is in no database, log or event, it goes when
the person has something forgotten, and it is the same whether they write or speak. A feeling is never kept as a fact about them.
Facts come first: this shapes how something is said, and never what. It does not touch refusals, read-backs or the words for danger.
"""
from __future__ import annotations

import logging
import re
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from app.local import assembled, epoch, tenancy

log = logging.getLogger("app.local.companion")

HOLDS_S = 2 * 60 * 60.0
NAME_EVERY = 3
ROW = 2                         # so many replies in a row may end in a question
GRAM = 4                        # so many words in a row, said before, are a phrase that is not said again
STRESS, GOOD, PLAY, HONEST, RECAP, WRONG, PLAIN = "stress", "good_news", "playful", "honest", "recap", "correction", "plain"

_I = re.IGNORECASE
_WRONG = re.compile(r"^(?:no|nope|nah|hey)?[,.! ]*(?:that(?:'s| is| was)|this (?:is|was)|it(?:'s| is))? ?(?:not (?:what|the thing) i (?:asked|meant|said|wanted)|not (?:right|it|true)$|wrong\b)|\byou (?:misunderstood|got (?:that|it|me) wrong|didn't (?:listen|understand|answer)|aren't listening|keep (?:getting|saying))", _I)
_HONEST = re.compile(r"\b(?:be honest|honestly|be frank|(?:tell me )?the truth|your honest|what do you (?:really |honestly )?think)\b", _I)
_GOOD = re.compile(r"\b(?:went (?:really |so |very |super )?(?:well|great|good|smoothly)|nailed it|crushed it|(?:got|landed|won) (?:the|my|a|an|our) (?:\w+ ){0,2}(?:job|offer|role|deal|contract|funding|grant|visa|award|client)|(?:i|we) (?:won|did it|made it|shipped|launched|passed|closed|got in)"
                   r"|got (?:accepted|promoted|funded|hired)|(?:great|good|amazing|big) news|finally (?:works?|done|finished|working)|it (?:worked|works)|so (?:happy|proud|excited)|i'm (?:happy|proud|excited|thrilled|relieved))\b", _I)
_HARD = re.compile(r"\b(?:(?:long|hard|rough|tough|bad|terrible|awful|crazy|exhausting) (?:day|week|night|morning|afternoon|meeting|call)|tired|exhaust\w*|drained|worn out|burn(?:ed|t) out|stress\w*|overwhelm\w*|swamped|frustrat\w*|worried|anxious|nervous|sad|upset|angry|disappoint\w*|lonely|fed up"
                   r"|can't (?:sleep|focus|cope|keep up)|didn't (?:go|sleep) well|(?:meetings?|calls?) (?:all|the whole)|back[- ]to[- ]back|got rejected|too much (?:to do|work|going on))\b", _I)
_STRONG = re.compile(r"\b(?:so|really|very|completely|totally|absolutely|exhausted|overwhelmed|awful|terrible|can't cope|fed up)\b", _I)
_PLAY = re.compile(r"\b(?:ha(?:ha)+|lol|joke|funny|for a (?:\w+ )?(?:bear|owl|robot|penguin|kitty|cat|butler|machine|computer))\b|^(?:(?:hey|ha|wow|vox)[, ]+)*you(?:'re|r| are) (?:pretty |quite |so |very |really |such a )?(?:smart|clever|cute|funny|silly|blue|small|adorable|good|great|the best|sweet)\b", _I)
_HERE = re.compile(r"\bi(?:'m| am) (?:right |always |still )?here (?:for you|if|to help|to listen|whenever|when)|\bi(?:'ve| have) got you\b|\byou're not alone\b|\bi'll help you through\b", _I)
# "Do you want to talk, or should we ...?": the first half is the question.
_EITHER = re.compile(r"^(?P<first>.{12,}?),? or (?:should|would|shall|do|are|is|maybe|perhaps|just|we|i|rather|switch|talk|take|keep|try|something|let)\b.*\?$", _I)

_WHAT = {
    STRESS: "They share something tiring or hard. React to exactly that in a few kind words, before anything else, and listen before you solve.",
    GOOD: "They have good news. Be glad about that very thing, by its name.",
    PLAY: "They are teasing or joking. Answer with one quick, dry, friendly line about yourself.",
    HONEST: "They want an honest opinion. Say what is true first, kindly and plainly. If you do not have the facts here, say that you would have to look.",
    WRONG: "You got it wrong. Own it in a few words, with no excuse, and ask what they meant.",
    PLAIN: "",
}
_LIKE = {
    STRESS: ("That sounds exhausting. What took the most out of you?", "A whole afternoon of calls would drain anyone. You've earned a slower evening.", "Ugh, that kind of day. I'm listening."),
    GOOD: ("That's wonderful! All that practice paid off.", "Yes! You called it last week, and there it is.", "Look at that. First try, too."),
    PLAY: ("Thanks. It's mostly software and round ears.", "I try. The fur is only for show.", "Careful, I might start asking for a raise."),
    WRONG: ("Sorry, I misread that. What did you mean?", "My mistake. Say it once more for me?"),
}


@dataclass
class State:
    feeling: str = ""
    intensity: int = 0
    support: str = "none"               # listen, help or none
    moves: deque = field(default_factory=lambda: deque(maxlen=6))
    phrases: deque = field(default_factory=lambda: deque(maxlen=400))
    openers: deque = field(default_factory=lambda: deque(maxlen=8))
    questions: int = 0                  # replies in a row that ended in one
    since_name: int = NAME_EVERY
    here: bool = False                  # "I'm here for you" was said
    at: float = field(default_factory=time.monotonic)
    epoch: int = field(default_factory=epoch.now)


@dataclass(frozen=True)
class Plan:
    situation: str
    question: bool                      # one may be asked
    name: str = ""                      # what to call them, when it is time for it
    called: str = ""                    # their name, to take it out when it is not
    here: bool = True
    before: tuple[str, ...] = ()        # how the last replies began

    def note(self) -> str:
        out = [_WHAT[self.situation]] if _WHAT.get(self.situation) else []
        out.append("You may end with one open question, never with a choice between two things." if self.question else "Ask nothing this time: end with a statement.")
        if self.called:
            out.append(f"Call them {self.called} once." if self.name else "Leave their name out this time.")
        if not self.here:
            out.append("Do not say again that you are here for them.")
        if self.before:
            out.append("Begin in other words than: " + "; ".join(f'"{x}"' for x in self.before) + ".")
        if like := _LIKE.get(self.situation):
            out.append("The manner, in words that were said to others; never use them as they are: " + " / ".join(like))
        out.append("Follow their preferences for how much warmth they want, and change no fact for it.")
        return " ".join(out)


_STATES: dict[str | None, State] = {}


def on(app) -> bool:
    return assembled.on(app)


def state() -> State:
    """The person's, whichever way they talk. A new one after two hours, and after something was forgotten."""
    who = tenancy.current_tenant()
    held = _STATES.get(who)
    if held is None or time.monotonic() - held.at > HOLDS_S or held.epoch != epoch.now():
        held = _STATES[who] = State()
    return held


def clear() -> None:
    _STATES.pop(tenancy.current_tenant(), None)


def situation_of(text: str) -> str:
    said = " ".join(text.replace("’", "'").split())
    for name, rule in ((WRONG, _WRONG), (HONEST, _HONEST), (GOOD, _GOOD), (PLAY, _PLAY), (STRESS, _HARD)):
        if rule.search(said) and not (name in (GOOD, STRESS) and said.endswith("?")):
            return name
    return PLAIN


def is_told(text: str) -> bool:
    """Good news, a hard day, or that Vox got it wrong: told and not asked, so it is answered and nothing is looked up for it."""
    return "?" not in text and len(text.split()) <= 25 and situation_of(text) in (GOOD, STRESS, WRONG)


def _name(app) -> str:
    from app.local.memory_store import profile

    held = profile.held(app)
    return held.name if held is not None else ""


def plan(app, text: str) -> Plan:
    s, kind = state(), situation_of(text)
    s.at = time.monotonic()
    if kind == STRESS:
        s.feeling, s.intensity, s.support = "tired", 2 if _STRONG.search(text) else 1, "listen"
    elif kind == GOOD:
        s.feeling, s.intensity, s.support = "glad", 1, "none"
    called = _name(app)
    # After a question about how they are, the next word on it is taken in and not asked about again.
    question = kind == WRONG or s.questions < (1 if kind == STRESS else ROW) and kind not in (PLAY, GOOD)
    s.moves.append(kind)
    log.info("companion: plan situation=%s question=%s", kind, question)
    return Plan(kind, question, called if called and s.since_name >= NAME_EVERY else "", called, not s.here, tuple(dict.fromkeys(list(s.openers)[-3:])))


def _words(text: str) -> list[str]:
    return re.findall(r"[\w']+", text.replace("’", "'").casefold())


def _grams(text: str) -> set[tuple[str, ...]]:
    w = _words(text)
    return {tuple(w[i:i + GRAM]) for i in range(len(w) - GRAM + 1)}


def _no_name(sentence: str, name: str) -> str:
    """Without the name where it only addresses them."""
    who = re.escape(name)
    out = re.sub(rf",\s*{who}(?=\s*[,.!?]|$)", "", sentence)
    out = re.sub(rf"^{who},\s+(\w)", lambda m: m[1].upper(), out)
    return out


class _Said:
    """One reply while it is given: what of it may be said."""

    def __init__(self, plan: Plan | None) -> None:
        self.plan, self.out, self.asked, self.named = plan, [], False, False

    def take(self, sentence: str) -> str | None:
        p, s, text = self.plan, state(), " ".join(sentence.split())
        if p is None or not text:
            return text or None
        if text.endswith("?"):
            if (m := _EITHER.match(text)) is not None:
                text = f"{m['first'].rstrip(' ,')}?"
            if (self.asked or not p.question) and self.out:
                return None
        if self.out and (_grams(text) & set(s.phrases) or _HERE.search(text) and not p.here):
            return None
        if p.called and p.called in text and (self.named or not p.name):
            text = _no_name(text, p.called)
        self.asked |= text.endswith("?")
        self.named |= bool(p.called) and p.called in text
        self.out.append(text)
        return text

    def end(self) -> str:
        _remember(" ".join(self.out), self.plan)
        return " ".join(self.out)


def _remember(reply: str, plan: Plan | None = None) -> None:
    if not reply:
        return
    s = state()
    s.questions = s.questions + 1 if reply.rstrip().endswith("?") else 0
    s.phrases.extend(_grams(reply))
    s.openers.append(" ".join(reply.split()[:3]).rstrip(".,!?"))
    s.here |= _HERE.search(reply) is not None
    s.since_name = 1 if plan is not None and plan.called and plan.called in reply else s.since_name + 1


def _sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if x]


def tidy(reply: str, plan: Plan) -> str:
    said = _Said(plan)
    for sentence in _sentences(reply):
        said.take(sentence)
    return said.end()


async def stream(sentences: AsyncIterator[str], plan: Plan | None) -> AsyncIterator[str]:
    """`plan` None: code wrote it. It is given as it stands, and only remembered."""
    said = _Said(plan)
    try:
        async for sentence in sentences:
            if plan is None:
                said.out.append(sentence)
                yield sentence
            elif (kept := said.take(sentence)) is not None:
                yield kept
    finally:
        said.end()


def passed(reply: str) -> None:
    _remember(reply)
