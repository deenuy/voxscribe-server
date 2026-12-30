"""The words of a check-in.

One or two short sentences, in a manner that differs from the last three, fitting the time of day, with the person's name
once. The fast local model writes them within five seconds from what it is given here and nothing else: the name, the time,
and how full the day is in general words. What it wrote is checked by code. When it is late, repeats one of the last twenty,
or fails a check, a line from the fixed pool is taken instead. Nothing here states a fact about the person.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass
from datetime import datetime

from app.local import llm_adapter
from app.local.memory_store.noticed import SENSITIVE
from app.local.voice.adapters.gate_policy import passes

log = logging.getLogger(__name__)

WRITE_S = 5.0
MOST_WORDS = 34
SAME = 0.6              # of the words shared with an earlier one: from here on it is the same again
STYLES = {
    "question": "a warm question about how they are doing",
    "encouragement": "a word of encouragement for the day",
    "humour": "light, kind humour, with no joke at their cost",
    "offer": "an offer of help with whatever is next",
    "break": "a gentle reminder to take a short break",
    "time": "a remark that fits this time of day",
    "steady": "a calm word that they can rely on you",
}
_SYSTEM = (
    "You are Vox, a personal assistant. By yourself, without being asked, you check in on the person you work for, as a caring friend would. "
    "Write one or two short sentences, at most 28 words in all. This time, make it {style}. {when} {name}{day}{strain}"
    "Do not mention health, money, emails or other people. State nothing about their day beyond what stands here. No guilt, no pressure, no "
    "urgency, nothing about being an AI, and no list. Do not begin with: {not_these}. Write only the sentences.")

# The fixed pool. {name} is theirs, or nothing. Each is tagged with its manner and, where it matters, the part of the day.
POOL: tuple[tuple[str, str, str], ...] = (
    ("question", "", "How is your day going{name}? I'm right here if you need a hand."),
    ("question", "", "Just looking in{name}. Is everything all right on your side?"),
    ("question", "morning", "Morning{name}. How are you starting out today? I'm around whenever you want me."),
    ("question", "afternoon", "Afternoon{name}. How are you holding up? I'm right here if you need a hand."),
    ("question", "evening", "Evening{name}. How did the day treat you? I'm here for whatever is left."),
    ("encouragement", "", "You're doing fine{name}. One thing at a time, and I'm with you for the rest."),
    ("encouragement", "", "Steady work today{name}. Say the word if you want something off your plate."),
    ("encouragement", "morning", "A good start counts{name}. Tell me if I can clear anything out of your way."),
    ("encouragement", "afternoon", "The long part of the day is behind you{name}. I can take the next small thing if you like."),
    ("encouragement", "evening", "Nearly there{name}. Leave the loose ends with me if you want to wind down."),
    ("humour", "", "This is your hourly proof that somebody is on your side{name}. Need anything?"),
    ("humour", "", "I was in the neighbourhood{name}, which is to say your desktop. All good?"),
    ("humour", "afternoon", "The afternoon slump has been spotted{name}. Want me to take something on while you fight it?"),
    ("humour", "morning", "The morning is still young{name}, and so is my patience. What can I take off your hands?"),
    ("offer", "", "If something is stuck{name}, hand it to me. I'm here."),
    ("offer", "", "I have time for you{name}. Is there anything I can look up, draft or sort?"),
    ("offer", "", "Whatever is next on your list{name}, I can help with it. Just say so."),
    ("offer", "evening", "Before the day ends{name}: anything you want me to note or prepare for tomorrow?"),
    ("break", "", "You have been at it a while{name}. A short stretch and some water would do you good."),
    ("break", "", "A minute away from the screen is allowed{name}. I'll keep watch here."),
    ("break", "afternoon", "A good moment for a breath of air{name}. Everything here will wait for you."),
    ("break", "evening", "It's getting late{name}. Give yourself a pause. I'm not going anywhere."),
    ("time", "morning", "Good morning{name}. Fresh hours ahead, and I'm here for all of them."),
    ("time", "afternoon", "The afternoon is here{name}. I'm around if anything comes up."),
    ("time", "evening", "The evening has come{name}. I hope there is some quiet in it for you."),
    ("time", "", "Another hour gone{name}. I hope it was a kind one. I'm here if not."),
    ("steady", "", "Whatever comes up{name}, you can count on me."),
    ("steady", "", "No need to answer{name}. I only want you to know that I'm here."),
    ("steady", "", "I've got your back today{name}. Call me when you want me."),
    ("steady", "evening", "You can rely on me for what is left of today{name}, and for tomorrow too."),
)

_WORD = re.compile(r"[a-z']+")
_END = re.compile(r"[.!?]+(?:\s|$)")
_NOT_THIS = re.compile(r"\b(?:AI|artificial|language model|never talk|ignor\w+|miss(?:ed)? you|you should|you must|urgent\w*|emails?|inbox)\b|\d|[\n*#:;]", re.I)
_TALK = re.compile(r"^\W*(?:sure|okay|ok|here(?:'s| is)|of course|certainly)\b[^.!?]*[:.!]\s*", re.I)


@dataclass(frozen=True)
class Written:
    text: str
    style: str
    by: str                 # model or pool


def part_of_day(now: datetime) -> str:
    return "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def same_again(text: str, earlier: list[str]) -> bool:
    mine, start = _words(text), " ".join(text.lower().split()[:4])
    for old in earlier:
        theirs = _words(old)
        if not mine or not theirs:
            continue
        if len(mine & theirs) / len(mine | theirs) >= SAME or " ".join(old.lower().split()[:4]) == start:
            return True
    return False


def fits(text: str, name: str, earlier: list[str]) -> bool:
    """What code can check of a line that a model wrote."""
    count = len(_END.findall(text))
    if not text or not 1 <= count <= 2 or len(text.split()) > MOST_WORDS or _NOT_THIS.search(text) or SENSITIVE.search(text):
        return False
    if name and len(re.findall(rf"\b{re.escape(name)}\b", text)) > 1:
        return False
    return not same_again(text, earlier)


def style_for(last_styles: list[str], rng: random.Random, only: tuple[str, ...] = ()) -> str:
    """One that the last three did not have. `only`: the manners of the mood that holds; with fewer than four of them, the last one is not taken again."""
    wanted = [s for s in STYLES if s in only] or list(STYLES)
    free = [s for s in wanted if s not in last_styles[:3 if len(wanted) > 3 else 1]]
    return rng.choice(free or wanted)


def from_pool(style: str, now: datetime, name: str, earlier: list[str], rng: random.Random) -> Written:
    part, who = part_of_day(now), f", {name}" if name else ""
    usable = [(s, line.format(name=who)) for s, when, line in POOL if when in ("", part)]
    fresh = [(s, line) for s, line in usable if not same_again(line, earlier)] or usable
    mine = [(s, line) for s, line in fresh if s == style] or fresh
    picked = rng.choice(mine)
    return Written(picked[1], picked[0], "pool")


async def write(app, *, name: str, now: datetime, day: str, strained: bool, earlier: list[str], last_styles: list[str],
                rng: random.Random | None = None, manner: str = "", only: tuple[str, ...] = ()) -> Written:
    """Never raises: the pool is always there. `manner` and `only`: the mood that holds, as a persona and its manners (app/local/moods)."""
    rng = rng or random.Random()
    style = style_for(last_styles, rng, only)
    settings = getattr(app.state, "settings", None)
    if getattr(settings, "providers", "") == "fake":
        return from_pool(style, now, name, earlier, rng)
    system = (f"{manner} " if manner else "") + _SYSTEM.format(
        style=STYLES[style], when=f"It is {now:%A} {part_of_day(now)}.", name=f"Their name is {name}: say it once. " if name else "",
        day={"busy": "Their day is busy. ", "open": "Their day is open. "}.get(day, ""),
        strain="Earlier today they said that they were under strain: be gentle, and do not ask them to explain. " if strained else "",
        not_these=", ".join(f'"{" ".join(t.split()[:2])}"' for t in earlier[:3]) or "anything stiff")
    try:
        parts: list[str] = []
        async with asyncio.timeout(WRITE_S):
            async for token in llm_adapter.stream_reply("Check in on them now.", model=getattr(settings, "voice_reply_model", "llama3.2"),
                                                        system_prompt=system, options={"num_predict": 70, "temperature": 0.9}):
                parts.append(token)
        text = _TALK.sub("", " ".join("".join(parts).split()).strip("\"' "))
        if fits(text, name, earlier) and passes(app, text):
            return Written(text, style, "model")
        log.info("checkins: what the model wrote was not taken")
    except Exception as exc:  # noqa: BLE001 - see above
        log.info("checkins: the model did not write in time (%s)", type(exc).__name__)
    return from_pool(style, now, name, earlier, rng)
