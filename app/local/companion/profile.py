"""What Vox knows about the person (AboutMe), and which of their questions is about themselves. By rule, from the meaning and not from one phrase.

    kind_of(text) -> one of KINDS, or None. No such question is looked up in a book, a document or on the web
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

IDENTITY, KNOWN, SUMMARY, WHERE, WORK, ROLES, STYLE, TALKED, TRAIT = "identity", "known", "summary", "where", "work", "roles", "style", "talked", "trait"
KINDS = (IDENTITY, KNOWN, SUMMARY, WHERE, WORK, ROLES, STYLE, TALKED, TRAIT)
MOST_WORDS = 30                 # a longer request wants more than this

_I = re.IGNORECASE
_ME = r"(?:me|myself)"
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (TALKED, re.compile(r"\bwhat (?:did|were|was|have|had) (?:we|i|you and i) (?:just |been |even |last )?(?:talk\w*|chat\w*|speak\w*|discuss\w*|ask\w*|say\w*|tell\w*)\b|\bwhere (?:were we|did we (?:leave off|stop))\b|\bwhat was (?:i|our last|the last|my last) (?:just )?(?:saying|asking|conversation|chat|question)\b"
                        r"|\b(?:remind me|recap|sum up|summari[sz]e) (?:what|our|this|the) (?:we|i|chat|conversation|talk)\b", _I)),
    (SUMMARY, re.compile(r"\b(?:summary|bio|overview|profile|rundown) of (?:me|my (?:background|career|experience|profile|work))\b|\bsummari[sz]e my (?:background|career|experience|profile)\b|\b(?:tell|give) me (?:about )?my (?:full |professional |whole )?(?:background|career|bio)\b", _I)),
    (IDENTITY, re.compile(r"\bwho (?:am i|i am|do you think i am)\b|\bdo you (?:even |really |actually |still )?(?:know|remember|recogni[sz]e) (?:me|who i am)\b(?! (?:to|when|that|if))|\bwhat(?:'s| is| was) my (?:first |full |last )?name\b|\b(?:do you )?(?:know|remember|recall) my name\b"
                          r"|\bwhat do you call me\b|\bsay my name\b|\bwhat am i to you\b|\bare we friends\b|\bwho are we to each other\b", _I)),
    (KNOWN, re.compile(rf"\b(?:what|how much|anything|everything|something|things?)\b[^.?!]{{0,40}}\byou (?:actually |really |already )?(?:know|remember|learned|learnt|have|got|can say|can tell)\b[^.?!]{{0,20}}\b(?:about|of|on) {_ME}\b"
                       rf"|\b(?:tell me about|describe|introduce|sum up|summari[sz]e) {_ME}\b|\bwhat do you (?:know|remember) about {_ME}\b|\btell me (?:something|anything|everything|what you know|more) about {_ME}\b", _I)),
    (WHERE, re.compile(r"\bwhere (?:do|am) i (?:live|living|based|located|from)\b|\bwhat (?:city|town|place) (?:do|am) i (?:live|living|based)?\b|\bwhich (?:city|town) (?:do|am) i\b", _I)),
    (ROLES, re.compile(r"\bwhat (?:kind of |sort of |type of |kinds of )?(?:roles?|jobs?|positions?|work|companies|startups?) (?:am i|do i|have i been) (?:looking|want|after|search\w*|interested|hunting|seek\w*)\b|\bwhat am i (?:looking for|after)\b"
                       r"|\bwhat(?:'s| is| are) my (?:career |professional |main |big |current )?(?:goals?|ambitions?|plans? for my career|dream job)\b", _I)),
    (WORK, re.compile(r"\bwhat (?:am i|have i been|'m i) (?:currently |mostly |even |busy )?(?:working on|building|making|doing these days|up to|busy with)\b|\bwhat(?:'s| is| are) my (?:current |main |active |side )?projects?\b|\bwhat (?:keeps|is keeping) me busy\b", _I)),
    (STYLE, re.compile(r"\bmy (?:communication|conversation|talking|speaking|writing) (?:style|preferences?)\b|\bhow (?:do|would) i (?:like|want|prefer) (?:you to|to be) (?:talk|speak|answer|spoken|talked|reply)\w*\b|\bhow (?:do you|should you|are you supposed to) (?:talk|speak) (?:to|with) me\b", _I)),
    (TRAIT, re.compile(r"\b(?:what(?:'s| is| are| was)|when(?:'s| is)|do you know|do you remember|can you tell me) (?:my )(?P<what>favou?rite \w+|birthday|age|job|profession|occupation|role|title|background|experience|expertise|speciali[sz]ation|field|industry|hobb(?:y|ies)|interests?|strengths?|passions?)\b"
                       r"|\bhow old am i\b|\bwhat do i (?:do for (?:a living|work)|like|enjoy|love)\b|\bhow (?:much|many years of|long) (?:experience )?(?:do i have|have i (?:been )?work\w*)\b", _I)),
)
# What names a place where they keep things, or a job for somebody else: these want that place, and not this.
_ELSEWHERE = re.compile(r"\b(?:books?|library|documents?|files?|recordings?|transcripts?|notes?|e-?mails?|inbox|calendar|agenda|lists?|to-?dos?|reminders?|web|internet|online|google|article|paper)\b", _I)
OF_WORK = re.compile(r"\b(?:build|project|working on|making|develop)", _I)
OF_ROLES = re.compile(r"\b(?:roles?|jobs?|positions?|looking for|goals?|want to become|career)\b", _I)
OF_JOB = re.compile(r"\b(?:job|profession|occupation|role|title|background|experience|expertise|speciali|field|industry|for a living|for work|how long|how many years)", _I)
_YEARS = re.compile(r"\s*\b(?:with|having|of|over|more than)?\s*\d+\+?\s*years?(?: of)?(?: (?:industry|professional|work|working))?(?: experience)?\b,?", _I)


@dataclass(frozen=True)
class AboutMe:
    """What Vox knows about the person, small enough to go along with every question."""

    name: str = ""
    relationship: str = ""      # what they are to Vox, in their words, from Personalize
    town: str = ""              # the town alone
    about: str = ""             # in their words, from Personalize
    facts: tuple[str, ...] = ()                 # what they asked to have remembered, in their words
    style: str = ""             # how they like to be spoken with, in words
    lately: tuple[str, ...] = ()                # what they said in the last two days, oldest first
    now: datetime | None = None

    def lines(self, kind: str, used: frozenset[str] = frozenset()) -> str:
        """FACTS, for the model: what bears on this question and nothing else, so that nothing of another matter is woven in."""
        said = [f'- "{x}"' for x in self.lately]
        if kind == TALKED:
            return "\n".join(["What they said to you lately, in this order:", *(f'{n}. "{x}"' for n, x in enumerate(self.lately[-3:], 1))])
        if kind == STYLE:
            return f"How they want you to talk with them: {self.style}" if self.style else ""
        rule = OF_WORK if kind == WORK else OF_ROLES if kind == ROLES else None
        rule = OF_WORK if kind == IDENTITY else rule                        # who they are is said already: only what a joke may be about
        told = [x for x in self.facts if rule is None or rule.search(x)]
        if kind == IDENTITY:                    # who they are, and nothing of what they do: that is another question
            return "\n".join(x for x in (f"Their name: {self.name}." if self.name else "", "What they said to you lately, oldest first:" if said else "", *said[-2:]) if x)
        if kind == KNOWN and (fresh := [x for x in told if not any(n in x.casefold() for n in used)]):
            told = fresh                        # nothing of theirs that was said already in this conversation
        whole = kind in (SUMMARY, TRAIT)
        out = [f"Their name: {self.name}." if self.name and kind not in (WORK, ROLES) else "", f"They live in {self.town}." if self.town and whole else ""]
        if self.about and (whole or kind == KNOWN or not told):
            out.append(f"About them, in their words: {self.about if whole else _YEARS.sub('', self.about)}")
        out += [f'They told you: "{x}"' for x in told]
        if kind in (WORK, IDENTITY, KNOWN) and self.lately:
            names = {w for x in self.facts if OF_WORK.search(x) for w in re.findall(r"(?<=\s)[A-Z][\w-]{3,}", x)}
            kept = said[-3:] if kind == IDENTITY else [x for x in said if any(n.casefold() in x.casefold() for n in names)][-3:]
            out += ["What they said to you lately, oldest first:", *kept] if kept else []
        return "\n".join(x for x in out if x)


def projects(told: tuple[str, ...]) -> tuple[str, ...]:
    """The names of what they said they build or work on, in the order they named them: a word with a capital that does not begin its sentence."""
    found = [w.rstrip(".,;:!?") for x in told if x and OF_WORK.search(x) for s in re.split(r"(?<=[.!?])\s+", x) if OF_WORK.search(s) for w in re.findall(r"(?<=\s)[A-Z][\w-]{3,}", s)]
    return tuple(dict.fromkeys(found))


def kind_of(text: str) -> str | None:
    said = " ".join(text.replace("’", "'").split())
    if not said or len(said.split()) > MOST_WORDS or _ELSEWHERE.search(said):
        return None
    found = [kind for kind, rule in _RULES if rule.search(said)]
    if IDENTITY in found and KNOWN in found:
        return KNOWN                    # "what's my name, and what do you know about me?" wants both, and gets the line as well
    return found[0] if found else None


def shape(kind: str, *, aloud: bool, tease: bool, times: int, named: bool = True, rel: str = "") -> str:
    """How much of an answer the question wants, for the model."""
    if kind in (IDENTITY, KNOWN) and times > 1:
        return (f"They asked you who they are, or something like it, {times} times in this conversation. Take that up lightly instead of saying it again, in one or two short sentences. "
                + ("Say their name. " if named else "Their name was just said, so leave it out. ") + "At most 20 words. Do not say what they build or look for, and use no phrase that you said before.")
    if kind == IDENTITY:
        return (f"Answer in one or two short sentences: their name, and in your own words what you two are to each other. They are your {rel or 'friend'}, and you are their companion, or sidekick. "
                + ("Then tease them a little, in a few words. " if tease else "") + "At most 20 words, and nothing about what they build or look for.")
    if kind == KNOWN:
        return (f"Answer in two or three short sentences, the way a friend sums somebody up. First their name, and in your own words what you two are to each other: they are your {rel or 'friend'}, and you are their companion, or sidekick. "
                "Then at most two things: what they are building, and what they are after. No list, no skills, no number of years.")
    if kind == SUMMARY:
        return f"Give a proper summary in {'three' if aloud else 'three or four'} full sentences: what they are and for how long, their fields, what they are building, and what they are looking for. Begin with \"You're\"."
    if kind == TALKED:
        return "Tell in one short sentence what they said, each number as a thing of its own and in the order of the numbers, beginning with \"You\". Say nothing about who they are. End there: no offer and no question."
    if kind == WORK:
        return "Answer in one or two short sentences like a friend who has watched them do it: the projects by their short names, with no explanation of what they are." + (" You may tease them that one of them gets less love." if tease else "")
    if kind == STYLE:
        return "Answer in one or two short sentences, from how they want you to talk with them and from nothing else."
    if kind == ROLES:
        return "Answer in one short sentence, in everyday words: the roles, the companies and the place."
    return "Answer in one short sentence. When it does not stand in FACTS, say in a few casual words that they have not told you yet and ask what it is. Suggest nothing."


def by_code(me: AboutMe, kind: str, asked: str, to_them) -> str:
    """True and plain, from the same parts: when the model is away, late, or wrote what is not known. `to_them`: their own words said back to them."""
    def told(text: str) -> str:
        said = re.sub(r"^you are\b", "you're", to_them(text), flags=_I)
        return f"{said[:1].upper()}{said[1:]}." if said else ""
    wrote = [s for s in re.split(r"(?<=[.!?])\s+", me.about) if s and not (me.name and me.name.casefold() in s.casefold())]
    if kind == TALKED:
        said = [f'"{x.rstrip(".?! ")}"' for x in me.lately[-3:]]
        return f"You said {', then '.join(said)}." if said else "We haven't talked about anything in the last two days."
    if kind == STYLE:
        return f"You like it like this: {me.style}" if me.style else "You haven't told me yet. How should I talk?"
    if kind == TRAIT:
        return told(wrote[0]) if wrote and OF_JOB.search(asked) else "No idea, you haven't told me yet. What is it?"
    if kind == WORK or kind == ROLES:
        rule = OF_WORK if kind == WORK else OF_ROLES
        return " ".join([told(x) for x in me.facts if rule.search(x)][:1]) or "You haven't told me that yet. What is it?"
    if kind in (IDENTITY, KNOWN):
        return " ".join([told(x) for rule in (OF_WORK, OF_ROLES) for x in me.facts if rule.search(x)][:2])
    return " ".join([x for x in (f"You're {me.name}." if me.name else "", *(told(s) for s in wrote[:1]), *(told(x) for x in me.facts)) if x][:4]) or "You haven't told me anything about yourself yet. Where shall we start?"
