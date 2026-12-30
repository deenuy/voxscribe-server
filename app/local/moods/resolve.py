"""Which mood holds now. Code only: no model is asked, so a spoken turn waits for nothing.

The order, the highest first:

    distress           the person sounds upset or in distress: Comfort, at once, and no playful mood
    their own choice   "Discreet" on the screen, or a mood chosen by hand or by voice, until the block ends or two hours passed
    a serious matter   work, money, health, the law, or a task with tools: the banter of a playful mood is dropped for this turn
    the timetable      when the person turned it on
    none               Vox as it always is

The one mood that is the person's to allow (Charm) holds only when they allowed it. Otherwise its hours are Unwind's.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.local.moods import profiles as p
from app.local.moods import schedule as sch

SCHEDULE, OVERRIDE, ADJUST, NONE = "schedule", "override", "adjust", "none"
OVERRIDE_MOST = timedelta(hours=2)

_DISTRESS = re.compile(
    r"\b(?:(?:i'?m|i am|i feel|feeling|i'?ve been)\s+(?:so |really |very |a bit |pretty |quite |kind of |just )*"
    r"(?:stressed|overwhelmed|exhausted|anxious|worn out|burn(?:ed|t) out|swamped|sad|down|upset|lonely|scared|afraid|hopeless|depressed|miserable|terrible|awful)"
    r"|i can'?t (?:cope|take (?:it|this)|go on|do this anymore)|(?:bad|rough|awful|terrible|hard|horrible) (?:day|week|night)|panic attack|i want to (?:die|disappear)|hurt myself|kill myself"
    r"|(?:passed away|died|funeral|broke up|got fired|lost my job))\b", re.I)
_SERIOUS = re.compile(
    r"\b(?:invoice|contract|deadline|meeting|budget|salary|tax(?:es)?|mortgage|loan|bank|invest\w*|debt|rent|insurance|doctor|hospital|symptoms?|medication|medicine|diagnos\w+|surgery|pain"
    r"|lawyer|legal|lawsuit|court|visa|immigration|police|emergency|urgent|schedule|calendar|remind(?:er)? me|email|draft|send|book (?:a|an|the)|search|look up|find (?:me )?(?:a|an|the))\b", re.I)
_QUICK = re.compile(r"\b(?:quick(?:ly)?|just tell me|short answer|in short|no time|in a hurry|tl;?dr)\b", re.I)
_GOOD_NEWS = re.compile(r"\b(?:great news|good news|i got (?:the job|in|it|promoted)|we won|i passed|i did it|finally (?:done|finished)|so happy|can'?t believe it worked)\b", re.I)
_JOKING = re.compile(r"\b(?:ha(?:ha)+|lol|just kidding|joking|that'?s funny|tell me a joke)\b", re.I)

# What the person says to change it. The whole turn is the request, give or take a "please" or the name of the assistant.
_ASK = r"^\W*(?:(?:hey |ok(?:ay)? )?vox[,.!]?\s+)?(?:please\s+)?(?:{})(?:\s+(?:please|now|vox))?\W*$"
WORDS: tuple[tuple[re.Pattern, str], ...] = tuple((re.compile(_ASK.format(words), re.I), to) for words, to in (
    (r"(?:switch to |go (?:in)?to |let'?s do )?work mode|focus mode|(?:let'?s |time to )?(?:get to work|focus)|be serious", p.FOCUS),
    (r"let'?s relax|relax mode|(?:let'?s |time to )?(?:unwind|chill)|i'?m off work|off duty", p.UNWIND),
    (r"be playful|(?:let'?s )?have some fun|lighten up", "playful"),
    (r"(?:go )?back to auto(?:matic)?|auto mood|follow (?:the|my) schedule|your usual mood", "auto"),
    (r"tone it down|dial it back|a bit less of that", "less"),
    (r"stop flirting|no (?:more )?flirting|don'?t flirt(?: with me)?", "no_flirt"),
    (r"discreet mode|be discreet|someone'?s here|i'?m not alone", "discreet"),
))
SAID = {            # what Vox answers when the person changed it. No digit, no claim about anything else
    p.FOCUS: "Work mode. I'll keep it short.", p.UNWIND: "All right, easy does it.", "playful": "Gladly. Let's keep it light.",
    "auto": "Back to my usual rhythm.", "less": "Of course. I'll tone it down.", "no_flirt": "Of course. No more of that.",
    "discreet": "Understood. Strictly business.",
}


@dataclass(frozen=True)
class Settings:
    auto: bool = False
    charm: bool = False
    charm_level: str = "subtle"
    charm_aloud: bool = False
    discreet: bool = False
    override_mood: str | None = None
    override_until: datetime | None = None
    weekday: tuple[sch.Block, ...] = sch.WEEKDAY
    weekend: tuple[sch.Block, ...] = sch.WEEKEND


@dataclass(frozen=True)
class Resolved:
    mood: str | None                # None: Vox as it always is
    source: str
    until: datetime | None = None   # when the timetable or the person's choice ends
    note: str = ""                  # for this turn only


def asked(text: str) -> str | None:
    """What the person asks of the mood with these words, or None."""
    if len(text) > 60:
        return None
    return next((to for pattern, to in WORDS if pattern.match(text.strip())), None)


def distressed(text: str) -> bool:
    return bool(_DISTRESS.search(text or ""))


def serious(text: str) -> bool:
    return bool(_SERIOUS.search(text or ""))


def _allowed(mood: str, s: Settings) -> str:
    return p.UNWIND if mood == p.CHARM and not s.charm else mood


def block_end(s: Settings, local: datetime) -> datetime:
    return sch.at(s.weekend if sch.is_weekend(local) else s.weekday, local)[1]


def standing(s: Settings, now: datetime, local: datetime, known: set[str]) -> Resolved:
    """The mood of a conversation that begins now: the person's choice, else the timetable. Nothing of this turn's words."""
    if s.discreet:
        return Resolved(p.FOCUS, OVERRIDE)
    if s.override_mood in known and s.override_until is not None and s.override_until > now:
        return Resolved(_allowed(s.override_mood, s), OVERRIDE, s.override_until)
    if not s.auto:
        return Resolved(None, NONE)
    block, ends = sch.at(s.weekend if sch.is_weekend(local) else s.weekday, local)
    mood = _allowed(block.mood, s)
    return Resolved(mood if mood in known else None, SCHEDULE, ends)


def for_turn(held: Resolved, text: str) -> Resolved:
    """The same, with this turn's words: distress first, then a serious matter, then small shifts. Only what a rule can read."""
    if distressed(text):
        return Resolved(p.COMFORT, ADJUST, note="They sound upset. Drop all banter and teasing now. Listen first, be gentle, and ask before you give advice.")
    if held.mood is None:
        return held
    if _QUICK.search(text):
        return Resolved(held.mood, ADJUST, held.until, "They are in a hurry: the answer first, in as few words as it takes, and no banter.")
    if serious(text) and held.mood in p.PLAYFUL:           # the one mood that is theirs to allow steps aside altogether
        return Resolved(p.UNWIND if held.mood == p.CHARM else held.mood, ADJUST, held.until, "This is a serious matter: no banter, no teasing and no flirting in this answer. Be clear and practical.")
    if _GOOD_NEWS.search(text):
        return Resolved(held.mood, ADJUST, held.until, "They have good news: be glad with them, with some energy.")
    if _JOKING.search(text) and held.mood not in (p.FOCUS, p.COMFORT):
        return Resolved(held.mood, ADJUST, held.until, "They are joking: you may be a little more playful in this answer.")
    return held
