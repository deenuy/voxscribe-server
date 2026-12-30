"""An answer to something that was told and not asked (VOX-PSN-004): a greeting, how the day was, a disappointment. Nothing is looked up, and nothing of it goes to the web.

Code decides what is told: a sentence about oneself that asks for nothing. What sounds like a danger to somebody's life is answered with fixed words and by no model.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable

from app.local import companion
from app.local.agents.models import ModelFailed
from app.local.ask import prompts
from app.local.ask.models import TASK, Models

log = logging.getLogger("app.local.ask.talk")
_I = re.IGNORECASE
SECONDS = 45
WARM = 0.5              # for a reply that is no fact: at the 0.1 of an answer the same line came back each time
NOTHING = "I'm here, but the AI on your engine did not answer just now. Tell me again in a moment."
DANGER = ("I'm really glad you told me. I'm an AI and can't be with you, and this matters too much for me alone. If you are in danger now, please call your local emergency number. "
          "Or call or text a crisis line, and stay near somebody you trust. Is there a person you can reach right now?")

_IN_DANGER = re.compile(r"\b(?:kill(?:ing)? myself|end(?:ing)? my life|(?:i(?:'m| am| feel| have been)[^.?!]{0,20}|feeling )suicidal|(?:hurt|harm)(?:ing)? myself|(?:don't|do not) want to (?:live|be alive|be here) any ?more|better off dead|want to die)\b", _I)
_HELLO = re.compile(r"(?:(?:hey|hi|hello|good (?:morning|afternoon|evening|night)|thanks|thank you(?: so much| very much)?|bye|goodbye|see you(?: tomorrow| later)?)\b[ ,!.]*(?:there|vox)?[ ,!.]*)*"
                    r"(?:how are you(?: doing)?(?: today| tonight)?|how(?:'s| is) it going|how do you do|what's up|how was your (?:day|night))?[ ?!.]*", _I)
_HI = re.compile(r"^(?:hey|hi|hello|yo|good (?:morning|afternoon|evening|night)|morning|evening|night|bye|goodbye|thanks|thank you)\b[, ]+(?:[\w'-]+[, ]*){1,4}[.!]*$", _I)
# Said to Vox about Vox, or in fun: "you're pretty smart for a bear", "do you ever sleep?", "tell me a joke". Answered, and never looked up.
_TO_VOX = re.compile(r"^(?:(?:hey|hi|ok|okay|well|so|oh|ha|haha|wow|vox|honestly|be honest)[,!. ]+)*(?:you(?:'re|r| are| look| sound| seem| know what| were| crack| make me)\b|are you (?!able|sure|going|free)|(?:do|did|can|could|would|will) you (?:ever |even |really |also )?(?:sleep|dream|eat|dance|sing|laugh|feel|like|love|hate|get (?:tired|bored|lonely)|have (?:feelings|a (?:body|soul|favou?rite|sense of humou?r)|fun))\b"
                     r"|(?:who|what) are you\b|who (?:made|built|created) you|how (?:smart|old|clever|tall) are you|what(?:'s| is) your (?:name|favou?rite|mood|story|secret)|tell me (?:a joke|something funny)|(?:nice|good|great|well) (?:one|job|done|work)(?:[ ,]+[\w'-]+){0,5}[ ,!.]*$|i (?:like|love) you\b|impressive|not bad)", _I)
_TOLD = re.compile(r"^(?:(?:hey|hi|ok|okay|well|so|ugh|oh|vox|honestly|today|yesterday|tonight|this (?:morning|week))[, ]+)*(?:i(?:'m|'ve|'d|'ll)?|we(?:'re|'ve)?)\b", _I)
# "My boat is called Heron", "my mascot is a walrus": one plain sentence that names something of theirs, or says what it is, is told too.
# Nothing else is: "my calendar is full today" may want the calendar, "my laptop is broken" help, and a goal is worked on (aims.py).
_MINE = re.compile(r"^(?:(?:hey|hi|ok|okay|well|so|oh|vox|by the way|btw)[, ]+)*(?:my|our) (?!(?:goal|dream|aim|plan|idea|question|problem|issue|task|job)\b)(?:(?!and\b|or\b)[\w'-]+ ){0,4}?"
                   r"(?:name is|(?:is|are) (?:called|named)|(?:is|was) an?) (?:[\w'-]+ ){0,5}[\w'-]+[.!]*$", _I)
# Words of a place that keeps things: they may want what is in it.
_KEPT = re.compile(r"\b(?:calendar|schedule|agenda|appointments?|meetings?|events?|reminders?|alarms?|timers?|lists?|to-?dos?|tasks?|notes?|e?-?mails?|inbox|messages?|books?|library|recordings?|files?|documents?|projects?|weather)\b", _I)
# What sounds like it and wants something: a task, a search, something of the person's lists or an entry.
_WANTS = re.compile(r"\b(?:want|need|would like|i'd like|look(?:ing)? for|searching for|wish to|wonder|remember|remind|note that|forget|promised|owe|have to|has to|must|should|help me|find|show|tell me|give me|write|draft|make|build|create|research|"
                    r"add|schedule|book|cancel|move|appointment at|meeting (?:at|with|on))\b", _I)
_FEELS = re.compile(r"\b(?:sad|down|tired|exhausted|frustrat\w+|disappoint\w+|angry|upset|stress\w*|overwhelm\w*|worried|anxious|afraid|scared|lonely|alone|hurt|proud|happy|glad|excited|relieved|nervous|fed up|burn(?:ed|t) out|"
                    r"hard day|long day|bad day|good day|great day|rough|didn't hear back|got rejected|rejected|turned (?:me )?down|passed away|lost my|miss (?:him|her|them|my))\b", _I)


def in_danger(text: str) -> bool:
    return _IN_DANGER.search(text.replace("’", "'")) is not None


def feels(text: str) -> bool:
    """Whether it says how somebody feels, and asks for nothing."""
    return "?" not in text and _FEELS.search(text.replace("\u2019", "'")) is not None and not _WANTS.search(text.replace("\u2019", "'"))


def is_news(text: str) -> bool:
    """Whether it tells something that a short "got it" suits: no greeting, no question, and nothing about how somebody feels."""
    said = " ".join(text.replace("\u2019", "'").split())
    return "?" not in said and _TOLD.match(said) is not None and not in_danger(said) and not feels(said)


def fits(text: str, *, went_on: bool = False) -> bool:
    """Whether something is told. `went_on`: the message before was such a one, and this one goes on with it."""
    said = " ".join(text.replace("’", "'").split())
    if in_danger(said) or _HELLO.fullmatch(said):
        return True
    if len(said) > 1_200:
        return False
    asks = "?" in said
    if companion.is_told(said) and not _WANTS.search(said):
        return True
    if _TO_VOX.match(said) and not _KEPT.search(said) and not re.search(r"\b(?:find|search|show|look up|remind|schedule|write|draft|send)\b", said, _I) and len(said.split()) <= 25:
        return True
    if (_TOLD.match(said) or _MINE.match(said) and not _KEPT.search(said)) and not asks and not _WANTS.search(said):
        return True
    if (companion.situation_of(said) == companion.SELF or companion.of_its_life(said)) and not _KEPT.search(said):
        return True             # "what do you look like?", "don't you get lonely?": Vox answers for itself
    if not asks and _HI.match(said) and not _KEPT.search(said) and not _WANTS.search(said):
        return True             # a greeting with a pet name in it
    if not asks and companion.situation_of(said) == companion.PLAY and not _KEPT.search(said) and not _WANTS.search(said) and len(said.split()) <= 25:
        return True             # "says the one who sits on my desktop all day": a tease is answered, and never looked up
    if went_on:             # "Yes, let's talk about it", "what do you think?"
        if asks and (_KEPT.search(said) or re.search(r"\bmy (?:day|week|month|weekend|morning|afternoon|evening|tomorrow)\b", said, _I)):
            return False        # how full their week is stands in the calendar, and is not made up
        if not asks and not _WANTS.search(said) and not _KEPT.search(said) and len(said.split()) <= 12:
            return True         # a short remark in the middle of a talk goes on with it
        return not _WANTS.search(said) and len(said.split()) <= 40 and re.search(r"\b(?:i|me|my|you|we|it|that|this|yes|yeah|no|not)\b", said, _I) is not None
    return feels(said) and len(said.split()) <= 25


async def write(models: Models, text: str, before: str, known: str, say: Callable[[str], None], fine: Callable[[str], bool], plan: companion.Plan | None = None) -> tuple[str, bool]:
    """(the answer, whether code wrote it). It is shown when it is whole and the policy's gate has seen it."""
    if in_danger(text):
        say(DANGER)
        return DANGER, True
    if models.offline:
        return "I hear you.", True
    task = "\n\n".join(filter(None, (f"Earlier in this conversation:\n{before}" if before else "", f"What you know about them:\n{known}" if known else "", f"This turn: {plan.note()}" if plan is not None else "", f"They say:\n{text}")))
    out, once_more = "", ""
    for _ in range(2):           # in writing a reply that is not Vox's own, or not in character, is written once more; then code trims it
        out = ""
        try:
            async for word in models.stream("talk", f"{prompts.get('talk')}{TASK}{task}{once_more}", timeout_s=SECONDS, temperature=WARM):
                out += word
        except ModelFailed as exc:
            log.warning("ask: a reply was not finished error=%s", exc.code)
            out = out[:max((m.end() for m in re.finditer(r"[.!?](?=\s)", out)), default=0)]
        out = out.strip()
        if plan is None:
            break
        if companion.copied(out, plan.like) or companion.borrowed(out, plan.like, f"{text} {before} {known} {getattr(models, 'manner', '')}"):
            why, told = "copied", "Your last try was one of the examples. Say something of your own."
        else:
            why, told = companion.wrong(out, plan)
        if not why:
            break
        log.info("companion: once more situation=%s why=%s", plan.situation, why)
        once_more = f"\n\n{told}"
    if not out or not fine(out):
        return NOTHING, True
    if plan is not None:
        out = companion.tidy(out, plan)
    say(out)
    return out, False
