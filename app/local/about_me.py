"""Questions of the person about themselves, answered from what they told Vox, in the chat, in the small chat and by voice (VOX-AGT-024).

    kind_of(text)               which of KINDS the words ask for, or None. By rule, from their meaning and not from one phrase
    load(app)                   AboutMe: the name, the town, what they wrote about themselves, what they asked to have remembered, how they
                                like to be spoken with, and what they said lately
    answer(app, text, kind)     the reply. A model words it from AboutMe; code checks it, and writes it when the check fails or time is up
    denies(text)                whether an answer says that it does not know who they are, although AboutMe has a name

No book, document or page is looked at for this, so there is no citation. The profile is held ready (memory_store/profile.py) and made
again when something about the person changes, so nobody waits for it, and what was forgotten is gone from it. Where they live is the
town and never an address. No word of it goes to a log.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from app.local import assembled

log = logging.getLogger("app.local.about_me")

KNOWN, NAME, WHERE, WORK, ROLES, STYLE, TALKED, TRAIT = "known", "name", "where", "work", "roles", "style", "talked", "trait"
KINDS = (KNOWN, NAME, WHERE, WORK, ROLES, STYLE, TALKED, TRAIT)
MOST_WORDS = 30                 # a longer request wants more than this
LATELY_MIN, LATELY = 2 * 24 * 60, 6         # what was said in the last two days
SAID_CHARS = 160
CHAT_S, VOICE_S = 20.0, 2.6     # for the wording. By voice code speaks when the model is not there in time
CHAT_MOST, VOICE_MOST = 4, 3    # sentences
WARM = 0.4                      # so that the same question does not get the same words

_I = re.IGNORECASE
_ME = r"(?:me|myself)"
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (TALKED, re.compile(r"\bwhat (?:did|were|was|have|had) (?:we|i|you and i) (?:just |been |even |last )?(?:talk\w*|chat\w*|speak\w*|discuss\w*|ask\w*|say\w*|tell\w*)\b|\bwhere (?:were we|did we (?:leave off|stop))\b|\bwhat was (?:i|our last|the last|my last) (?:just )?(?:saying|asking|conversation|chat|question)\b"
                        r"|\b(?:remind me|recap|sum up|summari[sz]e) (?:what|our|this|the) (?:we|i|chat|conversation|talk)\b", _I)),
    (KNOWN, re.compile(rf"\b(?:what|how much|anything|everything|something|things?)\b[^.?!]{{0,40}}\byou (?:actually |really |already )?(?:know|remember|learned|learnt|have|got|can say|can tell)\b[^.?!]{{0,20}}\b(?:about|of|on) {_ME}\b"
                       rf"|\bwho (?:am i|i am|do you think i am)\b|\bdo you (?:even |really |actually )?(?:know|remember|recogni[sz]e) (?:me|who i am)\b(?! (?:to|when|that|if))|\b(?:tell me about|describe|introduce|sum up|summari[sz]e) (?:me|myself)\b"
                       rf"|\bwhat do you (?:know|remember) about {_ME}\b|\btell me (?:something|anything|everything|what you know) about {_ME}\b", _I)),
    (NAME, re.compile(r"\bwhat(?:'s| is| was) my (?:first |full |last )?name\b|\b(?:do you )?(?:know|remember|recall) my name\b|\bwhat do you call me\b|\bsay my name\b|\bwhat(?:'s| is) it that you call me\b", _I)),
    (WHERE, re.compile(r"\bwhere (?:do|am) i (?:live|living|based|located|from)\b|\bwhat (?:city|town|place) (?:do|am) i (?:live|living|based)?\b|\bwhich (?:city|town) (?:do|am) i\b", _I)),
    (ROLES, re.compile(r"\bwhat (?:kind of |sort of |type of |kinds of )?(?:roles?|jobs?|positions?|work|companies|startups?) (?:am i|do i|have i been) (?:looking|want|after|search\w*|interested|hunting|seek\w*)\b|\bwhat am i looking for\b"
                       r"|\bwhat(?:'s| is| are) my (?:career |professional |main |big |current )?(?:goals?|ambitions?|plans? for my career|dream job)\b", _I)),
    (WORK, re.compile(r"\bwhat (?:am i|have i been|'m i) (?:currently |mostly |even |busy )?(?:working on|building|making|doing these days|up to|busy with)\b|\bwhat(?:'s| is| are) my (?:current |main |active |side )?projects?\b|\bwhat (?:keeps|is keeping) me busy\b", _I)),
    (STYLE, re.compile(r"\bmy (?:communication|conversation|talking|speaking|writing) (?:style|preferences?)\b|\bhow (?:do|would) i (?:like|want|prefer) (?:you to|to be) (?:talk|speak|answer|spoken|talked|reply)\w*\b|\bhow (?:do you|should you|are you supposed to) (?:talk|speak) (?:to|with) me\b", _I)),
    (TRAIT, re.compile(r"\b(?:what(?:'s| is| are| was)|when(?:'s| is)|do you know|do you remember|can you tell me) (?:my )(?P<what>favou?rite \w+|birthday|age|job|profession|occupation|role|title|background|experience|expertise|speciali[sz]ation|field|industry|hobb(?:y|ies)|interests?|strengths?|passions?)\b"
                       r"|\bhow old am i\b|\bwhat do i (?:do for (?:a living|work)|like|enjoy|love)\b|\bhow (?:much|many years of|long) (?:experience )?(?:do i have|have i (?:been )?work\w*)\b", _I)),
)
# What names a place where they keep things, or a job for somebody else: these want that place, and not this.
_ELSEWHERE = re.compile(r"\b(?:books?|library|documents?|files?|recordings?|transcripts?|notes?|e-?mails?|inbox|calendar|agenda|lists?|to-?dos?|reminders?|web|internet|online|google|article|paper)\b", _I)
_DENIES = re.compile(r"\b(?:i )?(?:don't|do not|can't|cannot|couldn't|could not) (?:actually |really |currently )?(?:know|have|find|see|tell|recall|identify)\b[^.?!]{0,60}\b(?:your name|who you are|(?:details|information|anything|data|much) about you|personal (?:information|details))\b", _I)
_INSIDE = re.compile(r"\b(?:texts?|passages?|documents?|databases?|context|prompts?|provided|sources?|facts?|according to|instructions?|profile says|records?|on file|notes?)\b", _I)
_ADMITS = re.compile(r"\b(?:haven't|have not|didn't|did not|never|not yet|don't know|do not know|no idea)\b", _I)
_ORDINARY = frozenset("""i i'm i'd i'll i've vox ai you you're your you've and but so well hey hi of the a an it it's that that's what when where who how today yesterday tomorrow
    monday tuesday wednesday thursday friday saturday sunday morning afternoon evening tonight then after before earlier now also or not no yes ok okay sure course right""".split())
_OF_WORK = re.compile(r"\b(?:build|project|working on|making|develop)", _I)
_OF_ROLES = re.compile(r"\b(?:roles?|jobs?|positions?|looking for|goals?|want to become|career)\b", _I)
_FIGURE = re.compile(r"\d+(?:[.,]\d+)*")
_COUNT = re.compile(r"\b(?:ten|eleven|twelve|thirteen|fifteen|twenty|thirty|forty|fifty|hundred|decades?)\b", _I)


@dataclass(frozen=True)
class AboutMe:
    """What Vox knows about the person, small enough to go along with every question."""

    name: str = ""
    town: str = ""              # the town alone
    about: str = ""             # in their words, from Personalize
    facts: tuple[str, ...] = ()                 # what they asked to have remembered, in their words
    style: str = ""             # how they like to be spoken with, in words
    lately: tuple[tuple[str, str], ...] = ()    # (they, you): the last exchanges, oldest first
    now: datetime | None = None

    def lines(self, kind: str) -> str:
        """FACTS, for the model: what bears on this question and nothing else, so that nothing of another matter is woven in."""
        if kind == TALKED:
            return "\n".join(["What they said to you lately, oldest first:", *(f'- "{they}"' for they, _ in self.lately)])
        if kind == STYLE:
            return f"How they want you to talk with them: {self.style}" if self.style else ""
        rule = _OF_WORK if kind == WORK else _OF_ROLES if kind == ROLES else None
        told = [x for x in self.facts if rule is None or rule.search(x)]
        out = [f"Their name: {self.name}." if self.name else "", f"They live in {self.town}." if self.town and kind in (KNOWN, WHERE, TRAIT) else ""]
        if rule is None or not told:
            out.append(f"About them, in their words: {self.about}" if self.about else "")
        out += [f'They told you: "{x}"' for x in told]
        if self.lately and kind == WORK:
            out += ["What they said to you lately, oldest first:", *(f'- "{they}"' for they, _ in self.lately)]
        return "\n".join(x for x in out if x)


def on(app) -> bool:
    return assembled.on(app)


def kind_of(text: str) -> str | None:
    said = " ".join(text.replace("’", "'").split())
    if not said or len(said.split()) > MOST_WORDS or _ELSEWHERE.search(said):
        return None
    found = [kind for kind, rule in _RULES if rule.search(said)]
    if KNOWN in found or NAME in found and len(found) > 1 and TALKED not in found:
        return KNOWN                    # "what's my name, and what do you know about me?" wants both
    return found[0] if found else None


def _shape(kind: str, asked: str, most: int) -> str:
    """How much of an answer the question wants."""
    said = asked.replace("’", "'")
    if kind == KNOWN and re.search(r"\bdo you (?:even |really |actually )?(?:know|remember|recogni[sz]e) (?:me|who i am)\b", said, _I):
        return "Answer in one or two short sentences: warm and a little playful, with their name and one thing about them. No list of what they did."
    if kind == KNOWN and re.search(r"\bwho (?:am i|i am)\b", said, _I):
        return "Answer in one or two short sentences: their name, and in a few words what they do and make."
    if kind == KNOWN:
        return f"Answer in two to {'three' if most == VOICE_MOST else 'four'} short sentences: their name and what they are first, then what they are building, then what they are after."
    if kind == TALKED:
        return "Tell in one or two short sentences the last two or three things that they said or asked, in that order, beginning with \"You\". Say nothing about who they are. End there: no offer and no question."
    if kind == WORK:
        return "Answer in one or two short sentences, without their name: the projects by name. Add something they said lately only when it is about one of these projects."
    if kind == STYLE:
        return "Answer in one or two short sentences, without their name, from how they want you to talk with them and from nothing else."
    if kind == ROLES:
        return "Answer in one short sentence, without their name: the roles, the companies and the place."
    if kind == TRAIT:
        return "Answer in one short sentence, without their name. When it does not stand in FACTS, say that they have not told you yet and ask what it is."
    return "Answer in one or two short sentences."


def _again(reply: str, before: str) -> bool:
    """Whether most of it was said before in this conversation."""
    def grams(text: str) -> set[tuple[str, ...]]:
        w = re.findall(r"[\w']+", text.casefold())
        return {tuple(w[i:i + 4]) for i in range(len(w) - 3)}
    new = grams(reply)
    return bool(new) and len(new & grams(before)) > 0.4 * len(new)


def denies(text: str) -> bool:
    return _DENIES.search(text.replace("’", "'")) is not None


def _town(place: str) -> str:
    return place.split(",")[0].strip()


def _cut(text: str, most: int = SAID_CHARS) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0]


def described(style) -> str:
    """The settings under Personalize Vox as words."""
    from app.local.personal_style.words import STYLES

    def step(value: int, low: str, middle: str, high: str) -> str:
        return (low, middle, high)[min(2, max(0, value))]
    said = [STYLES[style.style].removeprefix("Be ").rstrip(".")] if style.style in STYLES else []
    said += [step(style.warmth, "matter-of-fact", "friendly without fuss", "warm"), step(style.directness, "criticism put gently", "balanced feedback", "plain, direct feedback"),
             step(style.depth, "everyday words", "a normal level of detail", "expert to expert"), step(style.length, "short answers", "answers of a normal length", "longer answers with reasons")]
    if style.voice_short:
        said.append("short when spoken")
    if style.listen_first:
        said.append("listening first when something is hard")
    return "; ".join(said) + (f'. In their words: "{_cut(style.manner, 200)}"' if getattr(style, "manner", "") else ".")


async def load(app, *, lately: bool = False, but: str | None = None) -> AboutMe:
    """Each part by itself: one that cannot be read costs only itself."""
    from app.local.ask.store import AskStore
    from app.local.personal_style.store import Styles

    picture, style, said = await assembled.assemble(app, assembled.TEXT), "", ()
    try:
        style = described(await Styles.for_app(app).read())
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("about_me: the style could not be read error=%s", type(exc).__name__)
    if lately:
        try:
            rows = await AskStore(app.state.store.pool).lately(LATELY_MIN, LATELY, but)
            said = tuple((_cut(r["question"]), _cut(r["answer"] or "")) for r in rows)
        except Exception as exc:  # noqa: BLE001 - see above
            log.warning("about_me: what was said lately could not be read error=%s", type(exc).__name__)
    return AboutMe(picture.name, _town(picture.place), " ".join(picture.about.split()), picture.facts, style, said, picture.now)


# ── the check of what the model wrote ────────────────────────────────────────

def _sentences(text: str) -> list[str]:
    return [s for x in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if (s := x.strip())]


def fine(reply: str, me: AboutMe, kind: str, asked: str, most: int) -> str:
    """Empty when the reply may be said, else a code for what is wrong with it."""
    from app.local.ask import offline

    said, known = reply.replace("’", "'"), f"{me.lines(kind)} {asked}"
    if not said.strip() or len(_sentences(said)) > most + 1:
        return "length"
    if denies(said) and me.name:
        return "denies"
    if _INSIDE.search(said) and not _INSIDE.search(asked):
        return "inside"
    if re.search(r"\[\d+\]|https?://|^\s*[-*•]", said, re.M):
        return "form"
    if kind in (KNOWN, NAME) and me.name and me.name.casefold() not in said.casefold():
        return "no_name"
    if any(f not in known.replace(",", "") for f in _FIGURE.findall(said.replace(",", ""))) or any(m[0].casefold() not in known.casefold() for m in _COUNT.finditer(said)):
        return "figure"
    there = set(re.findall(r"[\w'-]+", known.casefold()))
    for sentence in _sentences(said):
        words = re.findall(r"[\w'-]+", sentence)
        for w in words[1:]:
            plain = w.casefold().removesuffix("'s")
            if w[:1].isupper() and plain not in there and plain not in _ORDINARY:
                return "name"
    terms = set(offline.terms(known))
    for sentence in _sentences(said):
        own = [w for w in offline.terms(sentence) if len(w) > 3]
        claims = re.search(r"\b(?:you're|you are|you've|you have|you like|you love|you enjoy|you work|you live|your)\b", sentence, _I) and not sentence.endswith("?")
        if claims and not _ADMITS.search(sentence) and len(own) >= 3 and sum(w in terms for w in own) < 0.4 * len(own):
            return "not_told"
    return ""


# ── the same by code ─────────────────────────────────────────────────────────

def _to_them(text: str) -> str:
    from app.local.memory_store.recall import to_the_person

    said = to_the_person(text)
    said = re.sub(r"^you are\b", "you're", said, flags=_I)
    return f"{said[:1].upper()}{said[1:]}." if said else ""


def by_code(me: AboutMe, kind: str, asked: str, most: int) -> str:
    """True and plain, from the same parts: when the model is away, late, or wrote what is not known."""
    hello = f"You're {me.name}." if me.name else ""
    if kind == NAME:
        return hello or "You haven't told me your name yet. What should I call you?"
    if kind == WHERE:
        return f"You're in {me.town}." if me.town else "You haven't told me where you live yet. Which town is it?"
    if kind == TALKED:
        if not me.lately:
            return "We haven't talked about anything in the last two days. What's on your mind?"
        said = [f'"{they.rstrip(".?! ")}"' for they, _ in me.lately[-3:]]
        return f"You said {said[0]}." if len(said) == 1 else f"You said {', then '.join(said)}."
    if kind == STYLE:
        return f"You like it like this: {me.style}" if me.style else "You haven't told me yet how you like to be spoken with. How should I talk?"
    wrote = [s for s in _sentences(me.about) if me.name.casefold() not in s.casefold()] if me.name else _sentences(me.about)
    told = [_to_them(x) for x in me.facts]
    if kind == TRAIT and (not wrote or re.search(r"\b(?:job|profession|occupation|role|title|background|experience|expertise|speciali|field|industry|for a living|for work|how long|how many years)", asked, _I) is None):
        return "You haven't told me that yet. What is it?"
    if kind == TRAIT:
        return _to_them(wrote[0])
    if kind in (WORK, ROLES):
        word = _OF_WORK if kind == WORK else _OF_ROLES
        return " ".join([x for x in told if word.search(x)][:2]) or "You haven't told me that yet. What is it?"
    if me.name and told and re.search(r"\bdo you (?:even |really |actually )?(?:know|remember|recogni[sz]e)\b", asked, _I):
        return f"Of course, {me.name}. {told[0]}"
    if me.name and wrote and re.search(r"\bwho (?:am i|i am)\b", asked, _I):
        return f"{hello} {_to_them(wrote[0])}"
    return " ".join([x for x in (hello, *(_to_them(s) for s in wrote[:1]), *told) if x][:most]) or "You haven't told me anything about yourself yet. Where shall we start?"


async def answer(app, text: str, kind: str, *, aloud: bool = False, before: str = "", passes: Callable[[str], bool] = lambda _line: True, models=None) -> str:
    """The reply to a question about the person. `before`: what Vox said already in this conversation. `passes`: the gate."""
    from app.local.agents.models import ModelFailed
    from app.local.ask import prompts
    from app.local.ask.models import TASK, Models

    most = VOICE_MOST if aloud else CHAT_MOST
    me = await load(app, lately=kind in (TALKED, WORK))
    plain = by_code(me, kind, text, most)
    models = models or Models(app)
    if kind == NAME and aloud or kind == WHERE or models.offline:
        return plain
    told = f"FACTS\n{me.lines(kind)}\nEND OF FACTS\n\n" + (f"You said already:\n{before}\n\n" if before else "")
    ask = f"{told}{_shape(kind, text, most)}{' It is heard and not read.' if aloud else ''}\nThey ask:\n{text}"
    why = ""
    for _ in range(1 if aloud else 2):
        try:
            reply = "".join([w async for w in models.stream("about_me", f"{prompts.get('about_me')}{TASK}{ask}", timeout_s=VOICE_S if aloud else CHAT_S, most=160, temperature=WARM, patient=False)])
        except ModelFailed as exc:
            why = exc.code
            break
        reply = " ".join(reply.replace("**", "").split()).strip('"')
        why = fine(reply, me, kind, text, most) or ("again" if before and kind == KNOWN and _again(reply, before) else "no_question" if kind == TRAIT and _ADMITS.search(reply) and "?" not in reply else "")
        if not why and passes(reply):
            log.info("about_me: answered kind=%s by=model", kind)
            return reply
    log.info("about_me: answered kind=%s by=code why=%s", kind, why or "gate")
    return plain
