"""A long answer from the calendar, told a part at a time (VOX-TLS-011).

On a screen a week is read at a glance. By voice six entries take most of a minute, so more than MOST_AT_ONCE of them are summed
up and the others are offered:

    "You have six events next week. First, on Monday the fourth at ten in the morning, Review. Shall I go through the rest?"

The sentences are those that apple_dialog.say_events() made from the calendar and the gate has judged; none is written here but
the offer. The others wait for one turn of that conversation, for a short time: a yes reads them, a no ends it, and anything
else is a turn like any other. It only reads, so it stands in the way of nothing: the router asks it before everything else.

A person who stops for breath in "remind me on my upcoming appointments ... for next week" is answered at the pause, and what they
say then is only "for next week". Straight after a question to the calendar such words are the same question for those days.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta

from app.local import cards
from app.local.tools.apple import EVENTS_REST
from app.local.voice import spoken_time as st
from app.local.voice.calendar_words import STRETCH, plain

MOST_AT_ONCE = 3
OFFER_WINDOW = timedelta(seconds=20)
OFFER_LINE = "Shall I go through the rest?"
ENDED_LINE = "Okay."

_MORE = re.compile(
    r"^\W*(?:(?:yes|yeah|yep|yup|sure|okay|ok|please|and|uh+|um+)\W+)*"
    r"(?:(?:go|carry|read|keep)\s+(?:on|ahead|going|reading)|continue|(?:i\s+do|i\s+would|i'd\s+(?:like|love)\s+that|that\s+would\s+be\s+\w+)"
    r"|(?:what\s+(?:are|is|about)\s+)?(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:(?:read|tell|give|show|walk|take|run|go)\s+)?(?:me\s+)?(?:through\s+|over\s+)?"
    r"(?:(?:all\s+(?:of\s+)?)?(?:the\s+(?:rest|others?|other\s+(?:ones|events|appointments|meetings))|them(?:\s+all)?|it\s+all))"
    r"|what\s+else(?:\s+(?:is\s+there|do\s+i\s+have))?|tell\s+me\s+more)(?:\s+(?:of\s+(?:them|it)|for\s+me|then|please|thanks))*\W*$", re.IGNORECASE)

_DAYS_ONLY = re.compile(
    rf"^(?:(?:no|sorry|and|or|but|i\s+mean|i\s+meant|actually|what\s+about|how\s+about)[\s,]+)*(?:(?:for|on|in|of)\s+)?(?P<days>{STRETCH})(?:[\s,]+please)?\W*$",
    re.IGNORECASE)


@dataclass
class CalendarRest:
    """One per delegate, like the dialogs. What is kept is what may still be said: it goes with its session."""

    _kept: dict[str, tuple[str, ...]] = field(default_factory=dict)
    _card: dict[str, cards.Agenda] = field(default_factory=dict)   # what those look like, for who also sees the answer
    _asked: set[str] = field(default_factory=set)       # sessions whose last turn asked for the calendar

    def told(self, session_id: str, said: Sequence[str], *, screen: bool) -> list[str]:
        """What to say of an answer: the count, then one sentence for each entry. On a screen all of it."""
        self._asked.add(session_id)
        if screen or len(said) <= MOST_AT_ONCE + 1:
            return list(said)
        count, first, *others = said
        self._kept[session_id] = tuple(others)
        self._card.pop(session_id, None)
        if agenda := next((c for c in cards.shown() if isinstance(c, cards.Agenda)), None):
            self._card[session_id] = agenda.model_copy(update={"items": agenda.items[1:]})
        return [count, f"First, {first[0].lower()}{first[1:]}", OFFER_LINE]

    def answered(self, session_id: str, text: str, waited: timedelta | None) -> list[str] | None:
        """The answer to the offer, or None when the turn is about something else. Either way the offer is over."""
        others, card = self._kept.pop(session_id, None), self._card.pop(session_id, None)
        if others is None or (waited is not None and waited > OFFER_WINDOW):
            return None
        kind, more = st.classify_reply(text)
        if kind is st.ReplyKind.NO:
            return None if more else [ENDED_LINE]
        if kind is not st.ReplyKind.YES and not _MORE.match(text.replace("’", "'")):
            return None
        if card is not None:
            cards.show(card)
        return [EVENTS_REST, *others]

    def whole(self, session_id: str, text: str) -> str:
        """The question these words belong to, when they only name other days than the turn before; else the words as they are."""
        if session_id not in self._asked:
            return text
        self._asked.discard(session_id)
        days = _DAYS_ONLY.match(plain(text))
        return f"what's on my calendar {days['days']}" if days else text

    def has_pending(self, session_id: str) -> bool:
        return session_id in self._kept

    def session_closed(self, session_id: str) -> None:
        self._kept.pop(session_id, None)
        self._card.pop(session_id, None)
        self._asked.discard(session_id)

    def forget(self) -> None:
        self._kept.clear()
        self._card.clear()
        self._asked.clear()


__all__ = ["CalendarRest"]
