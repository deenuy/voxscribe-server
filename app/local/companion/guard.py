"""Plain code after the model has written: what of a reply may be said.

    identity(...)   a line for "who am I?", "do you know me?", "what's my name?", for the voice at once and for a reply that may not be said
    fine(...)       whether a reply about the person says only what is known of them; empty, or a code for what is wrong
    tidy / stream   questions, repeats, the name and "I'm here" in keeping with the plan; `stream` sentence by sentence, for the voice
    broke(...)      whether a sentence steps out of character: Vox as a stranger to itself, a denial of what it looks like, a worn phrase.
                    A chat reply is written once more for it; a spoken one loses the sentence
    spare(...)      a line in character from the card, when nothing of a reply was left
    copied(...)     whether a reply is one of the examples and nothing of its own
    passed(...)     what code wrote stands as it is and is only remembered
"""
from __future__ import annotations

import logging
import random
import re
from collections.abc import AsyncIterator

from app.local import assembled, dashes
from app.local.companion import examples
from app.local.companion.planner import (
    DISTRESS,
    GOOD,
    MAKER,
    PLAY,
    SELF,
    SINCERE,
    TOPIC,
    Plan,
    about_vox,
)
from app.local.companion.selfcard import LOOKS, SelfCard
from app.local.companion.state import GRAM, NAME_EVERY, State, counted, grams, on, sentences, state

log = logging.getLogger("app.local.companion")
_I = re.IGNORECASE
MOST = 3                        # sentences of a reply to somebody in real trouble
SHORT = 2                       # ... of every other reply that is only talk: a third one spoils it
TALKED, SPOKEN = 4, 3           # ... of a reply on something they want to talk about, in writing and aloud
_NAMES = re.compile(r"(?<=[a-z,;:] )[A-Z][A-Za-z]{2,}")      # not at the beginning of a sentence
# What a character never says. Its insides, as a tired joke about machines:
_INSIDES = re.compile(r"\bmy (?:circuits?|circuitry|wir(?:es|ing)|processors?|algorithms?|code|servers?|sensors?|programming|software|hardware|data ?banks?|memory banks?|neural \w+|chips?|cpu|motherboard|batter(?:y|ies)|gears|bolts)\b"
                      r"|\b(?:circuits?|circuitry|beep(?:[ ,-]*boop)?|boop|does not compute|motherboard|0s and 1s|ones and zeros|zeros and ones|ghost in the machine|(?:is|as|like|just) a glitch|recharg\w+ (?:my|the|your) batter(?:y|ies)|virtual (?:high[- ]five|hug|fist[- ]bump))\b|\bi was programmed\b|\bmy (?:creators?|developers?|programmers?)\b", re.I)
# ... the words of a greeting card:
_CARD = re.compile(r"\b(?:wishing you|here's to|may (?:you|your|this|all)\b|cherish|so (?:very )?proud of you|congratulations on (?:this|your|such)|what an? (?:wonderful|fantastic|tremendous|incredible|amazing) (?:achievement|accomplishment|milestone)"
                   r"|(?:your )?hard work (?:has |really |truly )?(?:paid|pays) off|keep (?:shining|up the (?:great|amazing|good|fantastic) work)|sky(?:'s| is) the limit|onwards? and upwards?|bright future|every step of the way"
                   r"|truly (?:inspiring|remarkable|deserve)|you deserve (?:all|every|this)|testament to|(?:warm(?:est)?|best|heartfelt) (?:wishes|congratulations)|bask in|savou?r (?:this|the) moment)\b", re.I)
# ... that it is not what they see on their desktop, or a lecture on what it is made of:
_NOT_IT = r"\b(?:i(?:'m| am) not (?:actually |really |exactly |technically |literally )?(?:an? |the |your )?(?:\w+ )?(?:{kind}|animal|creature|character|mascot)\b|not (?:actually |really )?an? (?:real |actual )?{kind}\b|no (?:actual |real )?(?:fur|paws|body)\b)"
_MADE_OF = re.compile(r"\bas an ai\b|\bi(?:'m| am) (?:just |only |actually |really |simply |technically |still )*(?:an? |the )?(?:ai|a\.i\.|artificial intelligence|language model|llm|(?:computer |software )?program|software|chat ?bot|bot|virtual assistant|digital assistant|voice assistant|machine|piece of (?:code|software))\b"
                      r"|\bi (?:don't|do not|can't|cannot) (?:actually |really |physically |technically )?(?:have|sit|live|own|feel|see|move)\b[^.?!]{0,30}\b(?:body|bodies|fur|paws|ears|legs|arms|desktop|desk|screen|physical|feelings|form)\b"
                      r"|\bi(?:'m| am) (?:not|no) (?:actually |really )?(?:physical|real|alive|a living)\b|\bi (?:only )?exist (?:as|in|only|purely)\b|\bjust (?:lines of )?code\b|\b(?:lumps?|piles?|bunch|bits?|balls?|blobs?|bundles?|pieces?|lines?|made|built|full) of (?:code|software|pixels|data|bytes)\b", re.I)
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

# The question of a help desk after an answer among friends, and a turn of phrase with a second meaning that nobody wants to hear:
_DESK = re.compile(r"^(?:would you like|do you want) (?:me )?to (?:see|know|hear|learn|explore|dive)\b.*\?$|^(?:let me know if|feel free to|is there anything else)\b", _I)
_DOUBLE = re.compile(r"\bturn(?:s|ed|ing)? me on\b", _I)
_SOFT = frozenset(("aside", "desk"))        # better said than a line that answers nothing, when it is all that there is

_HERE = re.compile(r"\bi(?:'m| am) (?:right |always |still )?(?:here|around)\b(?: (?:for you|if|to help|to listen|whenever|when))?|\bi(?:'ve| have) got you\b|\byou're not alone\b|\bhelp you through\b", _I)
# "Do you want to talk, or should we ...?": the first half is the question.
_EITHER = re.compile(r"^(?P<first>.{12,}?),? or (?:should|would|shall|do|are|is|maybe|perhaps|just|we|i|rather|switch|talk|take|keep|try|something|let)\b.*\?$", _I)
_TENDER = re.compile(r"\b(?:fat|ugly|bald|weight|wrinkl\w*|your (?:wife|husband|mom|mum|mother|dad|father|kids?|family|accent|religion|faith|country|salary|bank account|debts?)|broke|poor|rich|therap\w+|diagnos\w+|pray\w*|church|temple|mosque|(?:the )?only (?:guy|girl|man|woman)|dude|bro|sis)\b", _I)
_LOOKS = re.compile(r"\b(?:fat|ugly|bald|wrinkl\w*)\b", _I)          # what stays tender when they talk about faith, family or money themselves
_DENIES = re.compile(r"\b(?:i )?(?:don't|do not|can't|cannot|couldn't|could not) (?:actually |really |currently )?(?:know|have|find|see|tell|recall|identify)\b[^.?!]{0,60}\b(?:your name|who you are|(?:details|information|anything|data|much) about you|personal (?:information|details))\b", _I)
_INSIDE = re.compile(r"\b(?:texts?|passages?|documents?|databases?|context|prompts?|provided|sources?|facts?|according to|instructions?|profile says|records?|on file|notes?)\b", _I)
_ADMITS = re.compile(r"\b(?:haven't|have not|didn't|did not|never|not yet|don't know|do not know|no idea|no clue)\b", _I)
_FIGURE = re.compile(r"\d+(?:[.,]\d+)*")
_COUNT = re.compile(r"\b(?:ten|eleven|twelve|thirteen|fifteen|twenty|thirty|forty|fifty|hundred|decades?)\b", _I)
_ORDINARY = frozenset("""i i'm i'd i'll i've vox ai you you're your you've and but so well hey hi of the a an it it's that that's what when where who how today yesterday tomorrow
    monday tuesday wednesday thursday friday saturday sunday morning afternoon evening tonight then after before earlier now also or not no yes ok okay sure course right""".split())
_STOP = frozenset("the and for with that this your you're you are was were have has had from into about what when where which who how why not but our out own too very just been being than then them they their there here also only more most some such can will would could should did does done over".split())


_PLAIN = frozenset(w[:6] for w in "sounds rough want talk what wore worst that's yeah anyone evening afternoon quiet easy sorry right here take time tell much little mean said again back calls meetings long done good great first really something still another everything happened need part hours".split())


def broke(sentence: str, plan: Plan | None) -> str:
    """Why this sentence may not be said in character, as a code for the log, or empty. `stranger`: it speaks of the product or of Vox as of
    somebody else. `denial`: it says that it is not what they see, or lectures on what it is made of, which only a sincere question may get.
    `insides`: a worn joke about machines. `card`: the words of a greeting card. `aside`: it speaks about the person and not to them. `third`: it speaks of itself as "the bear"."""
    said, card = sentence.replace("\u2019", "'"), plan.card if plan is not None else None
    topic = plan is not None and plan.situation == TOPIC       # there they speak of ideas: "a glitch in the code" is a picture, and "my circuits" is still a joke about itself
    if any(not topic or m.group(0).lower().startswith(("my ", "i was")) for m in _INSIDES.finditer(said)) and not (plan is not None and _INSIDES.search(plan.heard)):
        return "insides"
    if _CARD.search(said):
        return "card"
    if _DOUBLE.search(said):
        return "double"
    if _DESK.search(said.strip()):
        return "desk"
    if plan.called and re.search(rf"\b{re.escape(plan.called)}(?:'s\b| (?:built|made|created|designed|wrote|programmed|did|is|was|has|does|work|project|demo)\b)", said):
        return "aside"              # said about them and not to them: "<name> built ...", "<name>'s ..."
    if card is None:
        return ""
    asked = plan.situation == SELF          # asked what it is, it may say that it is an AI; in banter that is a step out of character
    if re.search(_NOT_IT.format(kind=re.escape(card.kind)), said, _I):
        return "denial"
    if _MADE_OF.search(said) and not asked:
        return "denial"
    if plan.situation == PLAY and (m := re.match(r"\W*(?:no,? )?i(?:(?:'m| am) not| do not| don't| never| did not| didn't) (?:\w+ )?(\w{3})", said, _I)) and re.search(rf"\b{m.group(1)}", plan.heard, _I):
        return "denial"             # "I'm not sitting, I'm ...": what they said of it is taken back
    if (m := re.search(rf"\bi(?:'m| am) (?:an? |the |your )(?:[\w-]+ ){{0,3}}?({'|'.join(k for k, _ in LOOKS.values() if ' ' not in k)})\b", said, _I)) and m.group(1).lower() not in card.kind.split():
        return "denial"             # "you bet I'm a robot", said by the one who is a bear
    if not asked and re.search(rf"\b{re.escape(card.product)} is (?:me|who i am|what i am)\b|\bi(?:'m| am) {re.escape(card.product)}\b", said, _I):
        return "explained"          # they know who it is: a reply that explains it is no reply of a friend
    if re.search(rf"\b{re.escape(card.product)}\b", said) and not re.search(r"\b(?:we|we're|we've|we'll|we'd|our|ours|us|i|i'm|i've|i'll|i'd|me|my|mine|myself)\b", said, _I):
        return "stranger"           # "the VoxScribe demo sounds impressive": its own demo, told like news of somebody else
    if (re.search(rf"\b(?:the|a|an|this|that|your) (?:\w+ ){{0,3}}{re.escape(card.kind)}\b(?: \w+){{0,4}}? (?:is|was|feels|thinks|loves|likes|says|wants|will|would|has|did)\b", said, _I)
            and not re.search(r"\b(?:i|i'm|i've|i'll|i'd|me|my|myself)\b", said, _I)):
        return "third"              # "the bear on your screen is proud": of itself as of somebody else
    if re.search(rf"\b{re.escape(card.name)} (?:is|was|can|will|would|does|has|loves?|likes?|thinks?)\b|\b(?:your|that|the) (?:project|product|app|assistant|tool|software) (?:{re.escape(card.product)}{'' if topic else '|is|was|sounds|looks'})\b", said):
        return "stranger"
    return ""


def most_of(plan: Plan) -> int:
    """How many sentences this reply may have."""
    return MOST if plan.situation == DISTRESS else (SPOKEN if plan.aloud else TALKED) if plan.situation == TOPIC else SHORT


_ONCE_MORE = {
    "stranger": "Your last try spoke of {product} as if it were somebody else's. It is you: say \"we\" or \"I\".",
    "denial": "Your last try stepped out of character. You are the {kind} on their desktop: answer as that, and explain nothing about what you are.",
    "insides": "Your last try joked about machines. Say it as a friend would, with nothing about what is inside you.",
    "card": "Your last try sounded like a greeting card. Say it shorter and drier, the way a friend would.",
    "length": "Your last try was too long. {most} short sentences at most.",
    "explained": "Your last try explained who you are. They know. Just say \"we\" and go on.",
    "third": "Your last try spoke of yourself as of somebody else. Say \"I\".",
    "desk": "Your last try asked like a help desk. End with what you think.",
    "double": "Your last try had a second meaning. Say it in other words.",
    "aside": "Your last try spoke about them as if they were not there. Speak to them, as \"you\".",
}


def wrong(reply: str, plan: Plan | None) -> tuple[str, str]:
    """(why a whole reply should be written once more, what to tell its writer), or two empty strings. Only what would be said counts."""
    if plan is None:
        return "", ""
    parts, most = sentences(reply.replace("\u2019", "'")), most_of(plan)
    why = next((code for part in parts[:most] if (code := broke(part, plan))), "") or ("length" if len(parts) > most + 1 else "")
    card = plan.card or SelfCard()
    return why, _ONCE_MORE[why].format(product=card.product, kind=card.kind, most=most) if why else ""


def spare(plan: Plan) -> str:
    """A line in character when nothing of the reply could be said: from the card, and it claims nothing. Counted, for the log."""
    card, asked = plan.card or SelfCard(), about_vox(plan.heard) if plan.situation == SELF else ""
    if asked == SINCERE:
        pool = (f"Yes, I'm an AI. The {card.kind} is just how I dress for work.", f"I am an AI, yes. A {card.kind}-shaped one.")
    elif asked == MAKER:
        pool = ("You did. I'd know that typing anywhere.", "You did, remember?") if card.maker and card.maker == card.person else (f"The people behind {card.product} did.",)
    elif plan.situation == SELF:
        pool = (f"I'm {card.name}, the {card.kind} on your desktop.", f"{card.name}. Small, {card.kind}-shaped, and on your side.")
    elif plan.situation == GOOD:
        pool = ("We did that. I'm taking half the credit.", "That one is ours. Mostly yours, but ours.") if re.search(rf"\b{re.escape(card.product)}\b", plan.heard, _I) else examples.POOL["good_news"]
    elif plan.situation == PLAY:
        pool = ("Fair. I walked into that one.", "I'll allow it.", "Noted. I'm keeping score, you know.")
    elif plan.situation == DISTRESS:
        pool = ("I'm so sorry. I'm right here.",)
    else:
        pool = ("Mm. Tell me more.", "Go on, I'm listening.", "Fair enough.")
    s = state()
    line = random.choice([x for x in pool if x not in s.lines] or list(pool))
    s.lines.append(line)
    return line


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


def of_itself(reply: str, card: SelfCard | None) -> bool:
    """Whether an answer to a question about the person says who Vox is: "I'm Vox, your ...", asked "who am I?"."""
    said, name = reply.replace("\u2019", "'"), re.escape(card.name) if card is not None and card.name else "vox"
    return re.search(rf"^\W*(?:i'm|i am) (?:{name}|your|an?|the|just|still|only)\b|\bmy name is\b|\bi(?:'m| am) {name}\b", said, _I) is not None


def about_them(reply: str, name: str) -> bool:
    """Whether an answer to "who am I?" speaks of the person as of somebody else: "that's <name>", "their sidekick"."""
    said = reply.replace("\u2019", "'")
    return re.search(r"\b(?:their|them|they're|they are)\b" + (rf"|\bthat(?:'s| is) {re.escape(name)}\b" if name else ""), said, _I) is not None


def misnamed(reply: str, name: str) -> bool:
    return any(m[1].casefold() != name.casefold() for m in re.finditer(r"\b(?:[Yy]ou're|[Yy]ou are|[Yy]our name is) ([A-Z][a-z]+)\b", reply.replace("\u2019", "'")))


def repeats(reply: str) -> bool:
    """Whether it is nearly what was said lately."""
    mine = grams(reply)
    return bool(mine) and len(mine & set(state().phrases)) > 0.35 * len(mine)


def again(sentence: str) -> bool:
    """Whether Vox said this very sentence before in the talk, give or take a word at its beginning. Somebody who says it once more says so."""
    mine = grams(sentence)
    return len(mine) >= GRAM and len(mine & set(state().phrases)) > 0.6 * len(mine)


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
        self.plan, self.out, self.asked, self.named, self.cut, self.soft = plan, [], False, False, [], ""

    def take(self, sentence: str) -> str | None:
        p, s, text = self.plan, state(), " ".join(sentence.split())
        if p is None or not text:
            return text or None
        text = dashes.plain(text)
        if len(self.out) >= most_of(p):
            return None
        if why := broke(text, p):
            self.cut.append(why)
            self.soft = self.soft or (text if why in _SOFT else "")
            return None
        if p.situation == GOOD and any(w.casefold() not in p.heard.casefold() and w != p.called for w in _NAMES.findall(text)):
            return None         # "I got the job!" is not a job at one of their own projects
        if text.endswith("?"):
            if (m := _EITHER.match(text)) is not None:
                text = f"{m['first'].rstrip(' ,')}?"
            if (self.asked or not p.question) and self.out:
                return None
        topic = p.situation == TOPIC            # over twenty minutes four words in a row come back by themselves: there a sentence goes only when most of it was said before
        if self.out and ((repeats(text) if topic else grams(text) & set(s.phrases)) or _HERE.search(text) and not p.here or (_LOOKS if topic else _TENDER).search(text) and p.situation != DISTRESS):
            return None
        if p.called and p.called in text and (self.named or not p.name):
            text = _no_name(text, p.called)
        if topic and not self.out and not text.endswith("?") and again(text):
            text = "As I said, " + (text if re.match(r"I\b", text) else text[0].lower() + text[1:])
        self.asked |= text.endswith("?")
        self.named |= bool(p.called) and p.called in text
        self.out.append(text)
        return text

    def rest(self) -> str | None:
        """Nothing of it was left to say: a line in character that claims nothing."""
        if self.plan is None or self.out:
            return None
        self.out.append(self.soft or spare(self.plan))
        self.cut.append("kept" if self.soft else "spare")
        return self.out[0]

    def end(self) -> str:
        reply = " ".join(self.out)
        _remember(reply, self.plan.called if self.plan is not None else "")
        if self.plan is not None:
            fell, of = counted(f"talk_{self.plan.situation}", by_code="spare" in self.cut)
            if self.cut:
                log.info("companion: guard situation=%s cut=%s fallback=%s fallbacks=%d of=%d", self.plan.situation, ",".join(dict.fromkeys(self.cut)), "spare" in self.cut, fell, of)
        return reply


def _remember(reply: str, called: str = "") -> None:
    if not reply:
        return
    s: State = state()
    s.questions = s.questions + 1 if reply.rstrip().endswith("?") or re.search(r"(?:^|[.!] )tell me\b", reply, _I) else 0       # "tell me what happened" asks too
    s.since_question = 0 if s.questions else s.since_question + 1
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
    line = re.sub(r"\b(\d{1,2}):(\d\d)\b(?! ?[AaPp][Mm]\b)", lambda m: f"{(int(m[1]) + 11) % 12 + 1}{'' if m[2] == '00' else ':' + m[2]} {'AM' if int(m[1]) < 12 else 'PM'}", line)
    if on(app) and name and state().since_name >= NAME_EVERY and name not in line and re.match(r"You |Your |Nothing ", line):
        line = f"{name}, {line[0].lower()}{line[1:]}"
        state().since_name = 0
    return line


def hour_of(app) -> str:
    return assembled.part_of_day(assembled.now_of(app))
