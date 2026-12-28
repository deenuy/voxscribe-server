""" "Remind me ..." is talk, "add a reminder ..." is a task (VOX-TLS-006 item 11).

People say "remind me" when they want to be told something now: "remind me what's on tomorrow", "remind me who wrote Hamlet".
Taken as an order it ends in "At what time?", which answers nothing. told() turns such a sentence into the question it asks, and
the turn goes on with that question. What stays an order, and is still read back before it is set:

    the word itself                 "add a reminder ...", "set a reminder for five"
    something to do, or a moment    "remind me to call Sam", "remind me at five about the oven", "remind me in ten minutes"

Pure: no model, no clock.
"""
from __future__ import annotations

import re

from app.local.voice.calendar_words import plain

_I = re.IGNORECASE
_DAY = r"(?:today|tonight|tomorrow|(?:(?:this|next)\s+)?(?:mon|tues|wednes|thurs|fri|satur|sun)day|(?:this|next)\s+week(?:end)?)"
_REMIND_ME = re.compile(
    r"^\s*(?:(?:hey|hi|ok|okay)\s+vox\b[\s,]*)?(?:(?:please|can you|could you|would you|will you|just)[\s,]+)*remind\s+me(?:\s+again)?\s+(?P<rest>.+?)"
    r"(?:[\s,]+please)?[\s.?!]*$", _I | re.S)
_ASKS = re.compile(r"(?:what|who|whom|whose|when|where|why|how|which|whether|if)\b", _I)
_ON = re.compile(r"(?:of|about|on|regarding)\s+(?P<topic>(?!\w*(?:mon|tues|wednes|thurs|fri|satur|sun)day\b).+)", _I | re.S)
# A clock time or a length of time: the moment to be reminded at.
_MOMENT = re.compile(r"\b(?:at|by|around|before|after|until)\s+(?:\d|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|noon|midnight|half|quarter)"
                     r"|\bin\s+(?:an?|\d+|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|forty|half)\b[^.?!]*\b(?:minutes?|hours?|days?|weeks?)\b"
                     r"|\b\d{1,2}(?::\d{2})?\s*[ap]\.?m\b|\bo'?clock\b|\bevery\s+\w+", _I)
_TO_DO = re.compile(r"\bto\s+(?!(?:me|you|him|her|them|us)\b)\w+", _I)
_TOLD = re.compile(r"what\s+(?:i|we)\s+(?:told\s+you|said)\s+(?:to\s+you\s+)?about\s+(?P<topic>.+)", _I | re.S)
_THEY_SAID = re.compile(r"what\s+(?P<topic>(?!i\b|we\b|you\b)[\w']+(?:\s+[\w']+)?)\s+(?:said|told\s+me|asked(?:\s+(?:me|for))?|wanted)$", _I)
_CLAUSE = re.compile(r"(?P<asks>what|who|where|when|how\s+old|how\s+much|how\s+far)\s+(?P<topic>.+?)\s+(?P<be>is|are|was|were)$", _I | re.S)
_PLANNED = re.compile(r"what\s+(?:i|we)\s+(?:planned|wanted|have|had|need|needed)\s+to\s+(?:do|get\s+done)\b(?P<when>.*)", _I | re.S)
_TASKS = re.compile(r"(?:my|the)\s+(?:tasks|to[\s-]?dos|to[\s-]?do\s+list)\b(?P<when>.*)", _I | re.S)
_PROMISES = re.compile(r"(?:my\s+promises|what\s+i\s+promised)$", _I)
_DAY_NAMED = re.compile(rf"\b(?P<day>{_DAY})$", _I)


def _things(when: str) -> str:
    day = re.sub(r"^\s*for\s+", "", when)
    return " ".join(f"what's in Things {day}".split())


def told(text: str) -> str | None:
    """The question in a "remind me ..." that wants an answer now, or None when it is no such sentence."""
    said = _REMIND_ME.match(plain(text))
    if said is None:
        return None
    rest = said["rest"].strip()
    if _PROMISES.match(rest):
        return "what did I promise"
    if _ASKS.match(rest):
        earlier = _TOLD.match(rest)
        if earlier or (earlier := _THEY_SAID.match(rest)):          # only what the person told us; the model must not guess it
            return f"what did I tell you about {earlier['topic']}"
        if tasks := _PLANNED.match(rest):
            return _things(tasks["when"])
        clause = _CLAUSE.match(rest)
        return f"{clause['asks']} {clause['be']} {clause['topic']}" if clause else rest
    on = _ON.match(rest)
    if on is None or _MOMENT.search(rest) or _TO_DO.search(rest):
        return None
    topic = on["topic"].strip()
    if _PROMISES.match(topic):
        return "what did I promise"
    if tasks := _TASKS.match(topic):
        return _things(tasks["when"])
    if day := _DAY_NAMED.search(topic):
        return f"what's on my calendar {day['day']}"
    return f"what did I tell you about {topic}"
