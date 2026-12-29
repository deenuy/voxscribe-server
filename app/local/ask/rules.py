"""What code can tell of a question before any model is asked.

    lists(app, text, now)   the lists that the words ask for, and whether a list is the whole answer. The rules are the
                            assistant's own (voice/apple_dialog.py, things_dialog.py, reminder_dialog.py, chief_of_staff)
    parts(text)             the parts of a question that needs no plan: it stands alone, and no word of it points to a
                            person's own list, a time or an earlier sentence. It is looked for everywhere at once

Pure, but for the clock that is given.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta

from app.local.ask.offline import terms
from app.local.ask.tools.base import Call
from app.local.chief_of_staff import words as chief
from app.local.tools import builtin
from app.local.voice import apple_dialog, reminder_dialog, things_dialog
from app.local.voice.calendar_words import plain

_I = re.IGNORECASE


@dataclass(frozen=True)
class Lists:
    call: Call
    whole: bool         # the list is the answer: code writes it


# Every word of a question that a list answers whole. One word more, such as "dentist" or "prepare", asks for something in it.
_SAID = frozenset((
    "what what's whats which when who how is are am was do does did have has had got get give show read tell list check find see look say know want need would like can could may let "
    "me my mine i i'd we us our you your please vox hey ok okay so and the a an any some all of on in for to at from with it's there anything something nothing much many more else up "
    "come coming going upcoming next this that following couple days weeks months two three four five six eight nine ten fourteen rest open left still set scheduled planned booked happening lined free busy available today tonight tomorrow day days week weekend month "
    "morning afternoon evening night few seven coming monday tuesday wednesday thursday friday saturday sunday now soon ahead calendar schedule agenda appointment meeting event booking plans plan "
    "apple reminder reminders app things thing to-do todo to-dos todos do task list lists inbox someday anytime deadline deadlines due repeating "
    "promise promised promises commitment owe owes owed waiting made then both").split())
_MOST_WORDS = 16


def _whole(text: str) -> bool:
    return all(w in _SAID or w.removesuffix("s") in _SAID for w in re.findall(r"[a-z][a-z'-]*|\d+", text.lower().replace("’", "'")))


def lists(text: str) -> Lists | None:
    """At most one list: a question about two is planned."""
    said = plain(text)
    if len(said.split()) > _MOST_WORDS or len(re.findall(r"[?.!]+\s+\S", said)):
        return None
    found = _asked(said)
    if found is None:
        return None
    tool, query = found
    return Lists(Call(tool=tool, query=query, why="read the list"), _whole(said) or find(said) is not None or tool == "read_calendar" and one_time(said) or _FREE.search(said) is not None and tool == "read_calendar" and query == said[:300] and _TIME.search(said) is not None)


_DAY = re.compile(
    r"^(?:(?:hey|hi|ok|okay|so|and|good morning|vox|voxscribe|please)[,.! ]+)*(?:"
    r"(?:what|how)(?:'s|s| is| does| will| would)? (?:my|the) (?:whole |entire )?(?P<a>day|today|tomorrow)(?: (?P<a2>today|tomorrow))?(?: (?:look|looks|looking|shaping|going|be|like|up|out|to|so far))*(?: (?P<a3>today|tomorrow))?"
    r"|(?:can you |could you )?(?:give me |show me )?(?:an? |the |my )?(?:quick |short )?(?:overview|rundown|summary|brief|briefing|picture) (?:of|on|for) (?:my |the )?(?P<b>day|today|tomorrow)(?: (?P<b2>today|tomorrow))?"
    r"|(?:brief me on|walk me through|run me through|take me through) (?:my |the )?(?P<c>day|today|tomorrow)(?: (?P<c2>today|tomorrow))?)\W*$", _I)


_KINDS_OF_LIST = tuple(re.compile(p, _I) for p in (r"\b(?:events?|meetings?|appointments?|calendar|schedule|agenda)\b", r"\breminders?\b|\bdue\b", r"\bto-?dos?\b|\btasks?\b", r"\bpromises?\b|\bpromised\b"))


def _several(text: str) -> str | None:
    """"Do I have reminders and events tomorrow?" asks for two lists of one day: that is the day. A model that writes this from two lists has said that one is empty when it was not."""
    said, days = plain(text).lower(), {d for d in ("today", "tomorrow") if re.search(rf"\b{d}\b", text, _I)}
    return days.pop() if len(days) == 1 and sum(p.search(said) is not None for p in _KINDS_OF_LIST) >= 2 and _whole(said) and len(said.split()) <= _MOST_WORDS else None


def day(text: str) -> str | None:
    """"today" or "tomorrow" when the whole day is asked for, or more than one list of it."""
    found = _DAY.match(" ".join(text.replace("’", "'").split()))
    if found is None:
        return _several(text)
    return None if found is None else "tomorrow" if "tomorrow" in (str(x).lower() for x in found.groups()) else "today"


def leans(text: str) -> bool:
    """Whether it points back to what was said before: "what about ...", "and ...", "is it ..."."""
    said = " ".join(text.split())
    return _LEANS.match(said) is not None or len(said.split()) <= 12 and _POINTS.search(_ANYBODY.sub("", said)) is not None


def records(text: str) -> Lists | None:
    """A question that the library's own records answer, or that is about what one book says."""
    from app.local.ask import shelf  # lazy: it uses the parts of a question from here

    return Lists(Call(tool="ask_library", query=text[:300], why="ask the library"), True) if shelf.asks(text) else None


def personal(text: str) -> bool:
    """Whether the question is about the person, and not about a book or the world."""
    return _OWN.search(_ANYBODY.sub("", re.sub(r"\bmy\s+(?:own\s+)?(?:books?|library)\b", "", text, flags=_I))) is not None


# "When is my dentist appointment?": one entry of the calendar by its name. Only for what stands in a calendar; "when is my book due" is another question.
_FIND = re.compile(r"^(?:(?:hey|ok|okay|so|and|vox|please)[\s,]+)*(?:when(?:'s| is| are)|what (?:time|day) (?:is|are)|which day (?:is|are)|when do i have|do i have)\s+(?:my|the|our|an?|any)\s+(?:next\s+)?(?P<what>(?:[\w'-]+\s+){0,4}?"
                   r"(?:appointments?|meetings?|calls?|interviews?|events?|sessions?|dentist|doctor|flight|party|birthday|lessons?|class|standup|stand-up|review|visit|exam|demo|dinner|lunch|1:1|one to one|fair|festival|concert|conference|wedding|match|show|trip|workshop|webinar|training|course|deadline|ceremony|club|rehearsal|practice|holiday|vacation))(?:\s+(?:with|at|for|about)\s+(?P<who>[a-z][\w' -]{1,40}))?\W*$", _I)
_NO_NAME = frozenset("appointment appointments meeting meetings call calls event events session sessions next my the an any with and for".split())


def find(text: str) -> list[str] | None:
    """The words of the name of an entry, when one is looked for."""
    m = _FIND.match(plain(" ".join(text.replace("’", "'").split())))
    if m is None:
        return None
    words = [w for w in re.findall(r"[\w:']+", f"{m['what']} {m['who'] or ''}".lower()) if w not in _NO_NAME]
    return words or None


# "Could I fit in a lunch at noon tomorrow?": whether one time is free. Worked out by code, because a model gets it wrong.
_ONE_TIME = re.compile(r"\b(?:fit|squeeze)\b[^?]*\bin\b|\b(?:am i|are we|will i be|would i be)\s+(?:still\s+)?(?:free|busy|available|open)\b[^?]*\b(?:at|from|between|for)\b|\b(?:do|would|will)\s+i\s+have\s+(?:any\s+)?(?:time|room|something|anything)\b[^?]*\bat\b"
                       r"|\bis\s+(?:noon|midday|\d{1,2}(?::\d\d)?\s*(?:am|pm)?)\b[^?]*\b(?:free|open|available|taken)\b|\b(?:can|could)\s+i\s+(?:meet|take|have|do|make|join)\b[^?]*\b(?:at|noon)\b", _I)
_CLOCK = re.compile(r"\bnoon\b|\bmidday\b|\b\d{1,2}:\d\d\b|\b\d{1,2}\s*(?:am|pm)\b|\b(?:at|from|between)\s+(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b", _I)


def one_time(text: str) -> bool:
    return _ONE_TIME.search(text) is not None and _CLOCK.search(text) is not None and _TIME.search(text) is not None


_THAT_DAY = re.compile(r"\b(?:on|for)?\s*(?:that|the same)\s+day\b", _I)
_DAY_AFTER = re.compile(r"\b(?:on\s+)?(?:the\s+(?:day\s+after(?:\s+that)?|next\s+day|following\s+day)|the\s+day\s+after)\b(?!\s+(?:tomorrow|today|the|my|we|i)\b)", _I)


def meant(text: str, before: str, now) -> str:
    """"The day after" and "that day" with the day that the question before spoke of. Without one it stays as it was said."""
    after = _DAY_AFTER.search(text)
    if after is None and _THAT_DAY.search(text) is None or not before:
        return text
    found = apple_dialog.question_range(before, now=now, tz=now.tzinfo)
    if found is None or found.words == "today" and "today" not in before.lower() or (found.end - found.start).days > 1:
        return text
    on = found.start.date() + timedelta(days=after is not None)
    ahead = (on - now.date()).days
    words = {0: "today", 1: "tomorrow"}.get(ahead, f"on {on:%A}" if 1 < ahead < 7 else f"on {on:%B} {on.day}")
    return (_DAY_AFTER if after else _THAT_DAY).sub(f" {words}", text).replace("  ", " ").strip()


_FREE = re.compile(r"\b(?:free|available|availability|open slots?|gaps?)\b", _I)
_FREE_SAID = frozenset("slot slots time times gap gaps hour hours half between availability room find next".split())


def _asked(said: str) -> tuple[str, str] | None:
    if find(said) or one_time(said):
        return "read_calendar", said[:300]
    # When there is time is worked out from the calendar by code (answer/build.py): a model gets it wrong.
    if _FREE.search(said) and _TIME.search(said) and all(w in _FREE_SAID or _whole(w) for w in re.findall(r"[a-z][a-z'-]*|\d+", said.lower())):
        return "read_calendar", said[:300]
    if (wanted := things_dialog.match(said)) is not None:
        if wanted.tool == builtin.THINGS_LIST and "list" in wanted.args and not wanted.cost:
            return "read_things", wanted.args["list"]
        return None
    apple = apple_dialog.match(said)
    if apple is not None:
        return {builtin.APPLE_EVENTS: ("read_calendar", said[:300]), builtin.APPLE_REMINDERS: ("read_apple_reminders", "")}.get(apple.tool)
    if reminder_dialog.match_intent(said) == reminder_dialog.LIST_REMINDERS:
        return "read_reminders", ""
    owed = chief.asks_commitments(said)
    return None if owed is None or owed[1] else ("read_promises", owed[0])


# Words that a plan is needed for: the person's own lists and things, a time to be worked out, or something said before.
_OWN = re.compile(r"\b(?:my|mine|our|ours|me|we|us|i|i'm|i've)\b", _I)
# Said of anybody, and an "it" that points to nothing.
_ANYBODY = re.compile(r"\bhow\s+(?:do|can|should|could|would)\s+i\b|\b(?:what|where|when)\s+(?:do|can|should)\s+i\s+(?:do|use|look|find|start|check|write)\b"
                      r"|\b(?:does|will|would)\s+it\s+take\b|\bis\s+it\s+(?:possible|safe|better|worth|true)\b", _I)
_TIME = re.compile(r"\b(?:today|tonight|tomorrow|yesterday|now|recent(?:ly)?|last|next|this|ago|(?:mon|tues|wednes|thurs|fri|satur|sun)day|latest|week|month)\b", _I)
_LEANS = re.compile(r"^(?:and|but|so|then|also|or|it|they|he|she|that|those|these|more|why not|what about|how about|tell me more|go on)\b", _I)
SPLIT = re.compile(r"\?\s+(?=\w)|;\s+|(?:,\s+|,?\s+and\s+)(?=(?:how|what|why|when|where|who|which|is|are|was|were|does|do|did|can|may|should)\b)", _I)
_POINTS = re.compile(r"\b(?:one|it|its|them|they|their|that|those|these|this|each|he|she|him|her|his)\b", _I)
MOST_PARTS = 3


def parts(text: str) -> list[tuple[str, str]] | None:
    """(part, words to look for) of each part, or None when a model has to plan."""
    said = " ".join(text.split())
    if len(said.split()) > 40 or _OWN.search(_ANYBODY.sub("", said)) or _TIME.search(said) or _LEANS.match(said):
        return None
    pieces = [p.strip(" ?.!,") for p in SPLIT.split(said) if p.strip(" ?.!,")]
    if not 1 <= len(pieces) <= MOST_PARTS or any(len(p.split()) < 2 for p in pieces):
        return None
    # "How is it made?" points to something said before; "how do I moor a boat so that it does not hang" to its own boat.
    if (points := _POINTS.search(first := _ANYBODY.sub("", pieces[0]))) and len(set(terms(first[: points.start()]))) < 2:
        return None
    # "how do I find one" is looked for together with what it points back to.
    return [(p, p if not n or not _POINTS.search(p) else f"{p} ({pieces[0]})") for n, p in enumerate(pieces)]
