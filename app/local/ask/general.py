"""An answer from what is generally known (VOX-GOL-009), for a question that nothing the person keeps answers: "what does a career coach do?".

Code decides which questions may have one. It is never asked for what needs a source: the person's own things, a named person or
product, anything of today, a number, a price, a date, health, law and money. Those end as before, with "not found" and the offer
to look on the web. The answer always carries the line that no page stands behind it, and the policy's gate has seen it.
"""
from __future__ import annotations

import logging
import re

from app.local.agents.models import ModelFailed
from app.local.ask import prompts, web
from app.local.ask.models import TASK, Models
from app.local.ask.reasons import Notice

log = logging.getLogger("app.local.ask.general")

SECONDS = 45
LINE = Notice("general_knowledge", "From general knowledge. No page or note of yours stands behind this.")
_I = re.IGNORECASE
_ASKS = re.compile(r"^(?:(?:hey |ok |okay )?vox[, ]+|please |so |and |can you |could you |would you )*(?:(?:tell me|explain|describe) |what(?:'s| is| are| does| do| makes?| should| can)\b|how (?:do|does|can|should|to|would)\b|why (?:do|does|is|are|should|would)\b"
                   r"|(?:give me |any )?(?:tips|ideas|advice)\b|(?:is|are) it (?:good|bad|normal|better|worth)\b|should (?:i|one|people|you)\b|when should\b)", _I)
# Of the person, of now, or exact: each needs a source.
_OWN = re.compile(r"\b(?:my|mine|our|ours|me and|we|us|i (?:said|have|had|did|wrote|promised|owe|keep|kept|saved|agreed)|(?:do|did|have|had|am|was) i|vox(?:scribe)?|you|your|yours|here|this|that|these|those|it|he|she|they|him|her|them|"
                  r"calendar|meetings?|reminders?|notes?|recordings?|e-?mails?|inbox|to-?dos?|tasks?|appointments?|library|books?|documents?|files?|project)\b", _I)
_EXACT = re.compile(r"\b(?:today|tonight|tomorrow|yesterday|now|current(?:ly)?|latest|newest|recent(?:ly)?|this (?:week|month|year)|news|weather|score|price|prices|cost|costs|cheap(?:est)?|rate|rates|stock|shares?|crypto\w*|bitcoin|"
                    r"how (?:many|much|old|tall|far|big)|percent(?:age)?|population|who|whom|whose|where|which year|what year|phone|address|opening hours|version|release|compare|vs|versus|best \w+ (?:for|to buy)|buy|"
                    r"weapons?|suicid\w*|self-harm|pills?|drugs?|pregnan\w*|disease|cancer|pain|treat(?:ment)?|cure|vaccin\w*|elections?|vote|politic\w*)\b|\$|€|£|%", _I)


# "Give me five to-dos to prepare for it" wants suggestions, and not the list of the person's own to-dos.
_SUGGEST = re.compile(r"^(?:(?:hey |ok |okay )?vox[, ]+|please |so |and |now |then |can you |could you )*(?:give|suggest|recommend|propose|think of|come up with|help me with)(?: me)?(?: with)? (?:a few|some|a couple of|(?:\d{1,2}|two|three|four|five|six|seven|eight|nine|ten)(?: more| other| good)?) "
                      r"(?:to-?dos?|tasks?|steps?|ideas?|tips?|questions?|things|ways|suggestions?|exercises?|topics?|points?|examples?)\b(?P<what>.{3,})$", _I)
_FROM_OWN = re.compile(r"\b(?:my|mine|our|from|due|overdue|scheduled|today|tomorrow|this week|i have|on the list|open)\b", _I)


def suggests(question: str) -> bool:
    """Whether suggestions are asked for: a number of steps or ideas for something, and nothing of what the person has."""
    said = " ".join(question.replace("\u2019", "'").split()).rstrip("?!. ")
    asked = _SUGGEST.match(said)
    return asked is not None and len(said) <= 300 and not _FROM_OWN.search(said) and not _EXACT.search(said) and not web.needs_care(said)


def fits(question: str) -> bool:
    """Whether what is generally known can answer it without a source."""
    said = " ".join(question.replace("’", "'").split())
    words = said.split()
    asked = _ASKS.match(said)
    if asked is None or not 3 <= len(words) <= 40 or web.needs_care(said):
        return False
    rest = said[asked.end():]
    if _OWN.search(rest) or _EXACT.search(said):
        return False
    # A name in the middle of a sentence is of somebody or something particular. Short capitals such as AI are none.
    return not any(w[:1].isupper() and not w.isupper() and w not in ("I", "I'm", "I'd", "I've") for w in re.findall(r"[A-Za-z][\w'-]*", rest))


async def write(models: Models, question: str, talk: str = "") -> str | None:
    """The answer, or None: then it stays "not found". `talk`: what was said before in this conversation, for "some pre-work"."""
    if models.offline:
        return None
    text = ""
    try:
        async for word in models.stream("general", f"{prompts.get('general')}{TASK}{f'Earlier in this conversation:{chr(10)}{talk}{chr(10)}{chr(10)}' if talk else ''}They ask:{chr(10)}{question}", timeout_s=SECONDS):
            text += word
    except ModelFailed as exc:
        log.warning("ask: a general answer was not finished error=%s", exc.code)
        return None                     # half an answer without a source is worse than none
    text = text.strip()
    return None if not text or "NOT_FOUND" in text else text
