""""What is my team working on?", typed or spoken: told from the board, with the same rows and the same numbers, and by no model.

Whole sentences only. "My team" with "working on", or the staff or the agents by name: "how is my team doing" may be about football.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from datetime import datetime

from app.local import assembled
from app.local.staff import board
from app.local.staff import states as st
from app.local.staff.states import Assignment
from app.local.voice import spoken_time as words

ALOUD = 3
_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|well|please|now)[, ]+)*(?:vox\b[, ]*)?(?:(?:so|and|tell me|can you tell me|remind me)[, ]+)*")
_NOW = r"(?: (?:right now|now|at the moment|currently|today|at present|these days))*"
_OURS = r"(?:my|our|your|the) (?:whole |entire )?"
_AI = rf"{_OURS}(?:ai (?:team|staff|agents)|staff|agents|team of agents)"
_ANY = rf"(?:{_AI}|{_OURS}team)"
_BE = r"(?:is|are|'s|'re)"
_ASKS = tuple(re.compile(rf"^(?:{p})$") for p in (
    rf"what(?: exactly)? ?{_BE} {_ANY}{_NOW} (?:working on|busy with){_NOW}",
    rf"what ?{_BE} {_AI}{_NOW} (?:doing|up to|on){_NOW}",
    rf"what ?{_BE} (?:everyone|everybody|each) (?:on|in|of) {_ANY} (?:working on|doing|busy with){_NOW}",
    rf"(?:who|which)(?: of (?:my|your|the) agents| agents?)? {_BE} working(?: on what| for me)?{_NOW}",
    rf"how ?{_BE} {_AI} (?:doing|getting on|coming along){_NOW}",
    rf"{_BE} {_AI}{_NOW} (?:busy|working)(?: on (?:anything|something))?{_NOW}",
    rf"(?:what(?: is|'s) the |give me (?:a|the) |show me the )?(?:status|state|update)(?: report)? (?:of|on|from) {_AI}",
    r"(?:my |the )?(?:ai (?:team|staff)|staff) (?:status|update|report)",
))


def asked(text: str) -> bool:
    plain = re.sub(r"\s+", " ", text.replace("’", "'").lower()).strip(" .!?,")
    plain = _LEAD.sub("", plain).strip(" ,")
    return any(p.match(plain) for p in _ASKS)


def _count(n: int, one: str, more: str) -> str:
    said = words.number_words(n)
    return f"{said[0].upper()}{said[1:]} {one if n == 1 else more}"


def _more(rest: int) -> list[str]:
    return [f"And {words.number_words(rest)} more."] if rest > 0 else []


def lines(b: board.Board, now: datetime, tz) -> list[str]:
    """What needs the person, who is at work, what waits for its time, and what is wrong. A step is said only when the work counts them."""
    names, counts = {x.id: x.name for x in b.agents}, b.counts

    def who(a: Assignment) -> str:
        return names.get(a.owner_id, "I")

    def title(a: Assignment) -> str:
        return a.title.rstrip(" .!?")

    def some(items: Sequence[Assignment], say) -> list[str]:
        return [*(say(a) for a in items[:ALOUD]), *_more(len(items) - ALOUD)]

    working, needs = b.of(st.WORKING), b.of(st.NEEDS_YOU)
    rest = sorted((a for a in b.open() if a.state not in (st.WORKING, st.NEEDS_YOU)), key=lambda a: (a.wake_at is None, a.wake_at or now))
    said = []
    if not counts["active"]:
        said.append("Nobody has any work right now.")
    elif not working:
        said.append("Nobody is at work this minute.")
    said += some(working, lambda a: f"{who(a)} {'am' if who(a) == 'I' else 'is'} working on {title(a)}{f', step {words.number_words(a.step)} of {words.number_words(a.steps)}' if a.steps else ''}.")
    if needs:
        said.append(f"{_count(len(needs), 'thing needs', 'things need')} you.")
        alike = Counter((title(a), "yes" if a.approvals else "choice") for a in needs)      # two of one name are told as two, and not as one said twice
        said += [f"{name} waits for your {what}{'' if n == 1 else ', and so does another one of that name' if n == 2 else f', and so do {words.number_words(n - 1)} others of that name'}."
                 for (name, what), n in list(alike.items())[:ALOUD]]
        said += _more(len(needs) - sum(list(alike.values())[:ALOUD]))
    if rest:
        said.append(f"{_count(len(rest), 'thing is', 'things are')} on watch or scheduled.")
        said += some(rest, lambda a: f"{title(a)}{' is paused' if a.state == st.PAUSED else ' has a problem, and is tried again' if a.trouble else f', next {words.say_moment(a.wake_at, now=now, tz=tz)}' if a.type == st.SCHEDULED and a.wake_at else ' goes on'}.")
    if b.health != board.ON_DUTY:
        said.append("Something behind the scenes needs a look. The board on Home says what.")
    free = [x.name for x in b.agents if not any(a.owner_id == x.id for a in b.open())]
    if free and len(free) == len(b.agents):
        said.append(f"All {words.number_words(len(free))} agents are free.")
    elif free:
        said.append(f"{_count(len(free), 'agent is', 'agents are')} free.")
    return said


async def told(app, text: str) -> list[str] | None:
    """The sentences, or None: these words ask something else."""
    if not asked(text):
        return None
    now = assembled.now_of(app)
    return lines(await board.read(app), now, now.tzinfo)
