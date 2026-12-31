"""What a person says about promises and the brief, matched by rule (VOX-AGT-015, VOX-AGT-016).

Pure: no model, no database, and the clock is passed in. A sentence that is not clearly one of these
matches nothing, and the turn goes on as if this module did not exist: a promise that was missed costs
less than one the person never made.

    promise(text, now=, tz=)    a commitment stated in the person's own words -> Promise | None
    asks_brief(text)            "what's my brief" -> "day"; "weekly review" -> "week"
    follows_brief(text)         "tell me more" -> "more"; "what's first?" -> "first"; "skip email" -> "no_mail"
    asks_commitments(text)      "what did I promise Sam" -> (direction, person or None)
    says_done(text)             "mark that done" -> ""; "mark the slides as done" -> "the slides"
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

from app.local.chief_of_staff.commitments import I_OWE, MAX_PERSON, MAX_WHAT, OWED_TO_ME
from app.local.voice import spoken_time as st

_I = re.IGNORECASE
_LEAD = re.compile(
    r"^\s*(?:(?:hey|hi|ok|okay|so|oh|and|also|well|right|actually|by the way|vox|please|note(?: down)?(?: that)?"
    r"|(?:please )?remember(?: that)?|don'?t forget(?: that)?|just so you know)\b[\s,:]*)*", _I)
_TAIL = re.compile(r"[\s,]*(?:\b(?:please|thanks|thank you|okay|ok|for me)\b)?[\s.!]*$", _I)

_WHO = r"(?P<person>(?:my|our|the|\w+'s)\s+[\w'-]+(?:\s+[\w'-]+)??|[\w'-]+(?:\s+(?-i:[A-Z])[\w'-]*){0,2})"
_WHEN_SAID = r"(?:\s+(?:yesterday|today|earlier(?: today)?|this (?:morning|afternoon|evening)|last (?:night|week|\w+day)))?"
_WILL = r"(?:\s+that)?\s+{}(?:'d|'ll|\s+would|\s+will)\s+"
_MINE = _WILL.format("(?:i|we)")
_THEIRS = _WILL.format("(?:he|she|they)")
_THING = (r"(?P<what>(?:(?:the|a|an|my|our|some|his|her|their|that|those|these|one|two|three|"
          r"four|five|six|seven|eight|nine|ten|twelve|twenty)\b|\d|\$"
          r"|[\w-]+(?:\s+[\w-]+)?\s+(?:dollars?|bucks|euros?|pounds?|cents))(?:.*\S)?)")

# Something to do, and not how the speaker is, feels or thinks: "I told Sam I'd be late".
_DEED = r"(?P<what>(?!(?:be|been|had|have\s+(?:to|been|had|loved|liked)|like|love|rather|think|never|not|try|already|prefer|hate|see|better)\b).+)"

_PROMISES = tuple((direction, re.compile(pattern + r"$", _I)) for direction, pattern in (
    (I_OWE, rf"i(?:'ve| have)?\s+promised\s+{_WHO}{_WHEN_SAID}(?:{_MINE}|\s+to\s+)(?P<what>.+)"),
    (I_OWE, rf"i(?:'ve| have)?\s+(?:promised(?:{_MINE}|\s+to\s+)|agreed\s+to\s+)(?P<what>.+)"),
    (I_OWE, rf"i(?:'ve| have)?\s+promised\s+{_WHO}\s+{_THING}"),
    (I_OWE, rf"i(?:'ve| have)?\s+told\s+{_WHO}{_WHEN_SAID}{_MINE}{_DEED}"),
    (I_OWE, rf"i\s+said{_MINE}{_DEED}"),
    (I_OWE, rf"i(?:'ve| have)?\s+(?:gave|given)\s+{_WHO}\s+my\s+word(?:{_MINE}|\s+to\s+)(?P<what>.+)"),
    (I_OWE, rf"i(?:'ve| have)?\s+made\s+(?:a|the)\s+promise\s+to\s+{_WHO}(?:{_MINE}|\s+to\s+)(?P<what>.+)"),
    (I_OWE, rf"i\s+(?:still\s+)?owe\s+{_WHO}\s+{_THING}"),
    (I_OWE, rf"(?:remind\s+me\s+to\s+|i\s+(?:need|have)\s+to\s+)?(?P<follow>follow\s+up)\s+with\s+{_WHO}(?P<what>.*)"),
    (I_OWE, rf"{_WHO}\s+is\s+(?:still\s+)?waiting\s+(?:for|on)\s+(?:me\s+to\s+(?P<what>.+)|(?P<mine>my\s+.+))"),
    (OWED_TO_ME, rf"{_WHO}\s+(?:still\s+)?owes\s+(?:me|us)\s+(?P<what>.+)"),
    (OWED_TO_ME, rf"{_WHO}(?:\s+has)?\s+(?P<vague>promised)(?:\s+(?:me|us))?(?:{_THEIRS}|\s+to\s+)(?P<what>.+)"),
    (OWED_TO_ME, rf"{_WHO}(?:\s+has)?\s+(?P<vague>promised)\s+(?:me|us)\s+{_THING}"),
    (OWED_TO_ME, rf"{_WHO}\s+(?P<said>said){_THEIRS}{_DEED}"),
    (OWED_TO_ME, rf"i(?:'m| am)\s+(?:still\s+)?waiting\s+(?:for|on)\s+(?P<what>.+?)\s+from\s+{_WHO}(?P<rest>\s+(?:by|before|on|until)\s+.+)?"),
    (OWED_TO_ME, rf"i(?:'m| am)\s+(?:still\s+)?(?P<vague>waiting)\s+(?:for|on)\s+{_WHO}\s+to\s+(?P<what>.+)"),
    (OWED_TO_ME, rf"i(?:'m| am)\s+(?:still\s+)?waiting\s+(?:for|on)\s+{_WHO}\s+for\s+(?P<what>.+)"),
))

_NOBODY = frozenset("""i you he she they we it who nobody everybody everyone somebody someone anyone that this
which what if me him her them us to for the a an my our
whoever myself yourself himself herself itself ourselves themselves""".split())
_SAID_KEPT = re.compile(r"\b(?:and|but|which|so)\s+(?:i|he|she|they)(?:'ve|'s| have| has)?\s+(?:just\s+|already\s+)?"
                        r"(?:did|done|sent|gave|given|paid|called|finished)\b|\balready\b", _I)
_FIGURE = re.compile(r"^(?:one$|a lot|everything|nothing|anything|something|a great deal|so much|too much|big time|it all|"
                     r"(?:a|an|my|the|some)\s+(?:big\s+|huge\s+)?(?:apolog\w+|favou?r|thanks?|thank you|explanation|"
                     r"drink|beer|pint|coffee|life|world|moon))\b", _I)
_DOUBT = re.compile(r"\b(?:if|unless|maybe|perhaps|supposedly|kidding|joking|imagine|suppose|pretend|hypothetically)\b"
                    r"|\b(?:but|though|although|except)\b.*(?:\b(?:not|never|no)\b|n't\b)"
                    r"|n't\s+(?:i|you|he|she|it|we|they)$|\b(?:right|no|yes|huh|eh)$", _I)
# Words before a day that tie it to something else than when the promise is due.
_NOT_DUE = re.compile(r"\b(?:for|the|about|of|from|since|every|each|with|after)\s*$", _I)
_BY = re.compile(r"[\s,]*\b(?:by|before|until|due(?:\s+(?:on|by))?|no later than|on)\s*$", _I)
_END_OF = re.compile(r"[\s,]*\b(?:by|before|at|until)\s+the\s+end\s+of\s+(?:the\s+|this\s+)?(?P<unit>day|week|month)$", _I)


@dataclass(frozen=True)
class Promise:
    direction: str
    what: str
    person: str | None = None
    due_on: date | None = None


def _plain(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'")
    return _TAIL.sub("", _LEAD.sub("", " ".join(text.split()), count=1))


def _month_end(day: date) -> date:
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _due(what: str, now: datetime, tz: tzinfo) -> tuple[str, date | None]:
    """(the words without the day, the day), when the words end in the day it is due."""
    today = now.astimezone(tz).date()
    if m := _END_OF.search(what):
        end = {"day": today, "week": today + timedelta(days=6 - today.weekday()), "month": _month_end(today)}
        return what[:m.start()], end[m.group("unit").lower()]
    # The parser wants "on Friday": what a person says is "by Friday".
    for m in re.finditer(r"\b(?:by|before|until|due)\s+(?:on\s+)?", what, _I):
        rest = what[m.end():]
        found = st.parse_day_range(f"on {rest}", now=now, tz=tz) or st.parse_day_range(rest, now=now, tz=tz)
        if found and found.span[1] >= len(rest) and (day := found.start.date()) >= today:
            # "By Monday", said on a Monday, is the next one.
            again = day == today and re.search(r"day$", rest, _I) and rest.lower() != "today"
            return what[:m.start()], day + timedelta(days=7 if again else 0)
    found = st.parse_day_range(what, now=now, tz=tz)
    if found is None or found.span[1] != len(what) or _NOT_DUE.search(what[:found.span[0]]):
        return what, None
    day = (found.end - timedelta(seconds=1)).date() if "week" in what[found.span[0]:].lower() else found.start.date()
    return _BY.sub("", what[:found.span[0]]), day


def _has_clock_time(text: str, now: datetime, tz: tzinfo) -> bool:
    return st.parse_when(text, now=now, tz=tz).refusal not in (st.Refusal.NOT_UNDERSTOOD, st.Refusal.NO_TIME_OF_DAY)


def promise(text: str, *, now: datetime, tz: tzinfo) -> Promise | None:
    said = _plain(text)
    if not said or "?" in said or re.search(r"[.!;]\s", said) or _DOUBT.search(said) or _SAID_KEPT.search(said):
        return None
    for direction, pattern in _PROMISES:
        m = pattern.fullmatch(said)
        if m is None:
            continue
        groups = m.groupdict()
        person = groups.get("person")
        if person and (person.lower().split()[0] in _NOBODY - {"my", "our", "the"} or person.lower() in _NOBODY):
            continue
        what = (groups["what"] or groups.get("mine") or "").strip(" ,") + (groups.get("rest") or "")
        if groups.get("follow"):
            if _has_clock_time(said, now, tz):
                return None                 # a reminder, which reads its time back first
            what, due_on = _due(what, now, tz)
            what = f"follow up {what.strip(' ,')}".strip()
        else:
            what, due_on = _due(what, now, tz)
        what = what.strip(" ,.")
        # "Joel said he'd paint", "the brochure promised us a view", "waiting for spring to arrive": without
        # a day or the person in it, words about somebody are a remark, and "the ..." may be a thing.
        to_me = due_on is not None or re.search(r"\b(?:me|us|my|our)\b", what, _I)
        if not to_me and (groups.get("said") or (groups.get("vague") and (
                person.lower().startswith("the ") or person.islower() and " " not in person))):
            return None
        if (not what or _FIGURE.match(what) or len(what) > MAX_WHAT or len(person or "") > MAX_PERSON
                or what.lower() in _NOBODY):
            return None
        return Promise(direction, what, _name(person), due_on)
    return None


def _name(person: str | None) -> str | None:
    """A name with a capital, whatever the recogniser wrote; "my sister" as it is."""
    if person is None or " " in person or not person.islower():
        return person
    return person.capitalize()


# ── questions and orders ─────────────────────────────────────────────────────

_ASK = r"(?:(?:can|could|will|would) you\s+)?(?:please\s+)?"
_BRIEF = re.compile(
    _ASK + r"(?:(?:what'?s|what is|give me|tell me|read(?: me)?|read out|play|let me hear|show me)\s+)?"
    r"(?:my|the|today'?s)\s+(?:morning\s+|daily\s+)?brief(?:ing)?(?:\s+(?:for\s+)?today)?"
    rf"|{_ASK}brief me(?:\s+(?:on\s+(?:my|the)\s+day|today))?|(?:morning|daily)\s+brief(?:ing)?", _I)
_WEEK = re.compile(
    _ASK + r"(?:(?:what'?s|give me|do|start|read(?: me)?|let'?s do)\s+)?(?:my|the|a|our)?\s*weekly review"
    rf"|{_ASK}review my week", _I)
# What may be asked right after the brief was said. The caller decides whether it was.
_FOLLOWS = tuple((part, re.compile(pattern, _I)) for part, pattern in (
    ("more", r"(?:yes[\s,]+)?(?:tell me more|more details?|details|give me (?:the )?details|go on)(?:\s+about\s+(?:it|that|them))?"),
    ("first", r"(?:what(?:'s| is| comes)|what do i do) first(?:\s+today)?"),
    ("no_mail", r"skip (?:the |my )?(?:e-?mails?|mails?)"),
))
_LIST = tuple((direction, re.compile(pattern, _I)) for direction, pattern in (
    (I_OWE, rf"what\s+(?:did|have)\s+i\s+promised?(?:\s+to)?(?:\s+{_WHO})?"),
    (I_OWE, rf"what\s+do\s+i\s+(?:still\s+)?owe(?:\s+{_WHO})?"),
    (I_OWE, rf"do\s+i\s+owe\s+{_WHO}\s+(?:anything|something)"),
    (I_OWE, r"(?:what are|list|read(?: me)?|show me|tell me)\s+my\s+(?:commitments|promises)"),
    (OWED_TO_ME, r"(?:what|who)\s+am\s+i\s+(?:still\s+)?waiting\s+(?:for|on)"),
    (OWED_TO_ME, r"who\s+owes\s+me(?:\s+(?:what|anything|something))?"),
    (OWED_TO_ME, rf"what\s+does\s+{_WHO}\s+(?:still\s+)?owe\s+me"),
    (OWED_TO_ME, rf"what\s+did\s+{_WHO}\s+promise(?:\s+me)?"),
))
_DONE = re.compile(
    _ASK + r"(?:mark|tick|check)\s+(?:(?P<it>that|it|this)(?:\s+(?:one|commitment|promise))?|(?P<what>.+?))\s+"
    r"(?:off|(?:as\s+)?(?:done|complete|completed|finished))", _I)
_EVERYONE = frozenset({"people", "anyone", "anybody", "everyone", "today", "yesterday"})


def _asked(text: str) -> str:
    return re.sub(r"[\s?]+$", "", _plain(text))


def asks_brief(text: str) -> str | None:
    said = _asked(text)
    return "week" if _WEEK.fullmatch(said) else "day" if _BRIEF.fullmatch(said) else None


def follows_brief(text: str) -> str | None:
    said = _asked(text)
    return next((part for part, pattern in _FOLLOWS if pattern.fullmatch(said)), None)


def asks_commitments(text: str) -> tuple[str, str | None] | None:
    said = _asked(text)
    for direction, pattern in _LIST:
        if m := pattern.fullmatch(said):
            person = m.groupdict().get("person")
            if person and person.lower() in _NOBODY | _EVERYONE:
                person = None
            return direction, _name(person)
    return None


def says_done(text: str) -> str | None:
    m = _DONE.fullmatch(_asked(text))
    if m is None or (m.group("what") or "").lower().startswith(("my reminder", "the reminder", "the timer")):
        return None
    return m.group("what") or ""
