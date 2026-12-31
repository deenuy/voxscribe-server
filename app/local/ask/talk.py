"""An answer to something that was told and not asked (VOX-PSN-004): a greeting, how the day was, a disappointment. Nothing is looked up, and nothing of it goes to the web.

Code decides what is talk, and talk is the rule: a turn is looked up only when it asks for something that a source can answer (seeks.py), or for a text
or a piece of work (aims.py). What sounds like a danger to somebody's life is answered with fixed words and by no model.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable

from app.local import companion
from app.local.agents.models import ModelFailed
from app.local.ask import aims, deeds, prompts, seeks
from app.local.ask.models import TASK, Models

log = logging.getLogger("app.local.ask.talk")
_I = re.IGNORECASE
SECONDS = 45
MOST_CHARS = 1_200       # more than this is a text that was pasted in, and no remark
WARM = 0.5              # for a reply that is no fact: at the 0.1 of an answer the same line came back each time
NOTHING = "I'm here, but the AI on your engine did not answer just now. Tell me again in a moment."        # only when no reply came
# A reply came and the policy's gate stopped it twice: the person is told that, and never that nothing answered.
STOPPED = "I had a reply and thought better of it. Tell me again, in other words if you like."
_STOPPED = "Your last try could not be shown. Say it more simply. Promise nothing, and do not say that you will watch, keep or do anything for them."
DANGER = ("I'm really glad you told me. I'm an AI and can't be with you, and this matters too much for me alone. If you are in danger now, please call your local emergency number. "
          "Or call or text a crisis line, and stay near somebody you trust. Is there a person you can reach right now?")

_IN_DANGER = re.compile(r"\b(?:kill(?:ing)? myself|end(?:ing)? my life|(?:i(?:'m| am| feel| have been)[^.?!]{0,20}|feeling )suicidal|(?:hurt|harm)(?:ing)? myself|(?:don't|do not) want to (?:live|be alive|be here) any ?more|better off dead|want to die)\b", _I)
_HELLO = re.compile(r"(?:(?:hey|hi|hello|good (?:morning|afternoon|evening|night)|thanks|thank you(?: so much| very much)?|bye|goodbye|see you(?: tomorrow| later)?)\b[ ,!.]*(?:there|vox)?[ ,!.]*)*"
                    r"(?:how are you(?: doing)?(?: today| tonight)?|how(?:'s| is) it going|how do you do|what's up|how was your (?:day|night))?[ ?!.]*", _I)
_TOLD = re.compile(r"^(?:(?:hey|hi|ok|okay|well|so|ugh|oh|vox|honestly|today|yesterday|tonight|this (?:morning|week))[, ]+)*(?:i(?:'m|'ve|'d|'ll)?|we(?:'re|'ve)?)\b", _I)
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


def small(text: str) -> bool:
    """Whether something is told, whatever else stands in it: a greeting, how somebody feels, good news, a tease, a plain sentence about oneself."""
    said = " ".join(text.replace("\u2019", "'").split())
    if in_danger(said) or _HELLO.fullmatch(said):
        return True
    if len(said) > MOST_CHARS:
        return False
    return feels(said) and len(said.split()) <= 25 or not _WANTS.search(said) and (companion.is_told(said) or "?" not in said and _TOLD.match(said) is not None)


def fits(text: str, *, went_on: bool = False, looked: bool = False, names_own: bool = False) -> bool:
    """Whether it is talk: nothing in it asks for a source, a text or a piece of work (seeks.py, aims.py). That is the rule, and what is looked up
    is the exception. `went_on`, `looked`: the message before was talk, or was looked up, and a short question goes on with it."""
    said = " ".join(text.replace("\u2019", "'").split())
    if small(said) and (not names_own or feels(said) or companion.is_told(said)):
        return True
    if len(said) > MOST_CHARS or names_own or aims.of(said) != aims.LOOKUP:
        return False
    return not seeks.source(said, after=seeks.TALKED if went_on else seeks.LOOKED if looked else "")


async def write(models: Models, text: str, before: str, known: str, say: Callable[[str], None], fine: Callable[[str], bool], plan: companion.Plan | None = None) -> tuple[str, bool]:
    """(the answer, whether code wrote it). It is shown when it is whole and the policy's gate has seen it."""
    if in_danger(text):
        say(DANGER)
        return DANGER, True
    if models.offline:
        return "I hear you.", True
    task = "\n\n".join(filter(None, (f"Earlier in this conversation:\n{before}" if before else "", f"What you know about them:\n{known}" if known else "", f"This turn: {plan.note()}" if plan is not None else "", deeds.FIRST if deeds.asks_a_deed(text) else "", f"They say:\n{text}")))
    out, once_more, deed, shown, gated = "", "", "", True, False
    for _ in range(2):           # a reply that says something was done, that is not Vox's own, not in character, or that the gate stops, is written once more
        out = ""
        try:
            async for word in models.stream("talk", f"{prompts.get('talk')}{TASK}{task}{once_more}", timeout_s=SECONDS, temperature=WARM):
                out += word
        except ModelFailed as exc:
            log.warning("ask: a reply was not finished error=%s", exc.code)
            out = out[:max((m.end() for m in re.finditer(r"[.!?](?=\s)", out)), default=0)]
        out = out.strip()
        deed, shown, gated = deeds.claimed(out, text), True, False
        if deed:                 # the writer has no tools: nothing was done, whatever it says (deeds.py)
            why, told = f"deed_{deed}", deeds.TOLD
        elif plan is not None and (companion.copied(out, plan.like) or companion.borrowed(out, plan.like, f"{text} {before} {known} {getattr(models, 'manner', '')}")):
            why, told = "copied", "Your last try was one of the examples. Say something of your own."
        else:
            why, told = companion.wrong(out, plan) if plan is not None else ("", "")
        if not why and out:
            gated = True
            if not (shown := fine(out)):
                why, told = "gate", _STOPPED
        if not why:
            break
        log.info("companion: once more situation=%s why=%s", plan.situation if plan is not None else "none", why)
        once_more = f"\n\n{told}"
    if not out:
        return NOTHING, True
    if not deed and not gated:      # a second try that is still out of character is trimmed by code below: the gate reads it as before
        shown = fine(out)
    if not deed and shown and plan is not None:
        out = companion.tidy(out, plan)
        deed = deeds.claimed(out, text)         # what is left of it after the guard is what they read: "Got it." with the sentence that handed it back cut off
    if deed:
        log.info("companion: fixed line why=deed_%s", deed)
        return (deeds.UNDONE if deeds.asked_for(text) else STOPPED), True
    if not shown:
        log.info("companion: fixed line why=gate")
        return STOPPED, True
    say(out)
    return out, False
