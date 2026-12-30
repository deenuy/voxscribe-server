"""What Vox says while a lookup runs (VOX-RPL-017), for every lookup that leaves the turn.

By how long this kind of lookup usually takes (the middle of its last runs, and until there are some, the record's guess):

    under 1.5 s     nothing: the answer comes
    1.5 to 4 s      one short line that says what is being looked at
    4 to 20 s       one question whose answer the lookup can use ("something light, or a thriller tonight?"), when this kind of
                    lookup has one that the person was not asked in the last seven days and has not answered lately. Else the line
    over 20 s       how long it will be, and where the answer will be

A ready answer is never held back for any of it: the line is said and the turn goes on as before. At most one question for
one lookup. The answer is kept (feeds/items.py, and as something the person said in memory), named back, and used: the
lookup is begun again with it, or what is kept is ranked by it. Nothing is asked when the words are about health, money or
bad news, when the person said "just tell me" in this session, or when they set this to off.

To add a kind of lookup, add a Lookup and a line to of().
"""
from __future__ import annotations

import logging
import re
import statistics
from collections import deque
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from app.local.ask import nearby
from app.local.feeds import movies
from app.local.feeds.items import Items

log = logging.getLogger(__name__)

FAST_MS, SHORT_MS, LONG_MS = 1500, 4000, 20_000
NOT_AGAIN = timedelta(days=7)
TIMES_KEPT, TIMES_NEEDED = 20, 3
NONE, USUAL, LINE, QUESTION, LATER = "none", "usual", "line", "question", "later"
LATER_LINE = "That will take about a minute. I'll tell you when I have it, and it will be in the chat."
SKIPPED = "Okay, no questions."


@dataclass(frozen=True)
class Slot:
    """One thing a lookup may ask about. `again`: the lookup is begun again with the answer. `when`: only for such words.
    `kept_as`: how the answer is kept in memory, as something the person said."""
    name: str
    questions: tuple[str, ...]
    lasts: timedelta
    kept_as: str
    again: bool = True
    when: re.Pattern | None = None


@dataclass(frozen=True)
class Lookup:
    name: str
    expected_ms: int            # until enough of its own runs were timed
    cache_ttl_s: int            # how long what it found stays good; 0: nothing is kept
    cancellable: bool
    bridge: str                 # NONE, LINE or QUESTION: the most it may say
    slots: tuple[Slot, ...] = ()
    lines: tuple[str, ...] = ()         # empty: the turn's own "let me check"
    sensitive: bool = False             # never a question, whatever the words


FILMS = Lookup("films", 9000, movies.TTL_S, True, QUESTION, (
    Slot(movies.MOOD, ("While I look: something light, or a thriller tonight?", "While I check: a comedy, a drama or a thriller?",
                       "While I look that up: something funny, or something tense?"), timedelta(seconds=movies.MOOD_S), "For a film to watch I asked for"),
), ("Checking this week's releases.", "Looking at what's new this week."))
PLACES = Lookup("places", 9000, 0, True, QUESTION, (
    Slot("places.food", ("While I look: any kind of food you feel like?", "While I check: something quick, or somewhere to sit down?"),
         timedelta(hours=3), "For a place to eat I asked for", when=re.compile(r"\b(?:eat|food|restaurants?|dinner|lunch|brunch|breakfast)\b", re.I)),
), ("Checking what's near you.", "Looking around your area."))
WEB = Lookup("web", 7000, 0, True, LINE)

_SENSITIVE = re.compile(
    r"\b(?:symptoms?|diagnos\w+|cancer|pain|doctor|hospital|emergency|urgent\w*|died|dying|death|funeral|accident|debt|loan|mortgage|tax(?:es)?|salary"
    r"|bank|insurance|lawsuit|lawyer|fired|laid off|bad news|medication|pills?|therapy)\b", re.I)
_SKIP = re.compile(r"\b(?:just tell me|just the answer|just answer|no questions|skip (?:it|that|the question))\b", re.I)
_ASKS_BACK = re.compile(r"\?|^\s*(?:what|which|who|when|where|why|how|can|could|did|do|does|is|are|will|would)\b", re.I)
_NO_WISH = re.compile(r"^\W*(?:i don'?t (?:know|care|mind)|no idea|whatever|anything|either|any|no preference|surprise me|you (?:choose|pick|decide)|not sure)\W*$", re.I)
_LEAD = re.compile(r"^\W*(?:(?:i(?:'d| would)? (?:like|want|prefer)|i'?m in the mood for|maybe|probably|let'?s (?:do|go with)|go with|how about|um+|uh+|oh|well|okay|ok)\W+)+", re.I)
_ARTICLE = re.compile(r"^(?:something|a|an|the|some)\s+", re.I)


@dataclass(frozen=True)
class Bridge:
    kind: str
    line: str = ""
    slot: Slot | None = None
    lookup: str = WEB.name


_TIMES: dict[str, deque[float]] = {}
_SAID: dict[str, int] = {}


def of(text: str) -> Lookup:
    if movies.asks(text, date.today()) is not None:
        return FILMS
    return PLACES if nearby.asks(text) is not None else WEB


def timed(request: str, seconds: float) -> None:
    """A lookup of this kind took this long."""
    lookup = of(request)
    _TIMES.setdefault(lookup.name, deque(maxlen=TIMES_KEPT)).append(max(0.0, seconds))
    log.info("bridge: lookup done kind=%s wait_ms=%d", lookup.name, seconds * 1000)


def expected_ms(lookup: Lookup) -> int:
    times = _TIMES.get(lookup.name, ())
    return int(statistics.median(times) * 1000) if len(times) >= TIMES_NEEDED else lookup.expected_ms


async def plan(app, text: str, *, plain: bool = False, now: datetime | None = None) -> Bridge:
    """What to say while this lookup runs. USUAL: the turn's own line. Never raises: a fault here is the usual line."""
    lookup = of(text)
    if not movies.on(app):
        return Bridge(USUAL, lookup=lookup.name)
    wait, now = expected_ms(lookup), now or datetime.now(UTC)
    if wait < FAST_MS:
        return _logged(Bridge(NONE, lookup=lookup.name), wait)
    if wait > LONG_MS:
        return _logged(Bridge(LATER, LATER_LINE, lookup=lookup.name), wait)
    said = _SAID[lookup.name] = _SAID.get(lookup.name, -1) + 1
    line = Bridge(LINE if lookup.lines else USUAL, lookup.lines[said % len(lookup.lines)] if lookup.lines else "", lookup=lookup.name)
    if lookup.bridge != QUESTION or lookup.sensitive or plain or _SENSITIVE.search(text):
        return _logged(line, wait)
    try:
        store = Items.for_app(app)
        chatter = (await store.prefs()).chatter
        if chatter == "off" or (wait < SHORT_MS and chatter != "chatty"):
            return _logged(line, wait)
        for slot in lookup.slots:
            if slot.when is not None and not slot.when.search(text):
                continue
            known = await store.slot(slot.name)
            if known.answered_at is not None and now - known.answered_at < slot.lasts:
                continue                # they said so lately: it is used, and not asked again
            for n, question in enumerate(slot.questions):
                before = await store.slot(f"{slot.name}#{n}")
                if before.asked_at is not None and now - before.asked_at < NOT_AGAIN:
                    continue
                await store.asked(f"{slot.name}#{n}")
                return _logged(Bridge(QUESTION, question, slot, lookup.name), wait)
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("bridge: no question could be chosen error=%s", type(exc).__name__)
    return _logged(line, wait)


def _logged(bridge: Bridge, wait_ms: int) -> Bridge:
    log.info("bridge: lookup begun kind=%s expected_ms=%d says=%s slot=%s", bridge.lookup, wait_ms, bridge.kind, bridge.slot.name if bridge.slot else "-")
    return bridge


def skips(text: str) -> bool:
    """ "Just tell me": no question for the rest of the session."""
    return _SKIP.search(text) is not None


def answer_of(text: str) -> str | None:
    """The answer to the question, in the person's words; "" when they have no wish; None when these words are no answer."""
    if _ASKS_BACK.search(text) or not 1 <= len(text.split()) <= 9:
        return None
    if _NO_WISH.match(text):
        return ""
    return _ARTICLE.sub("", _LEAD.sub("", text).strip(" .!,")).strip()[:60] or None


async def keep(app, slot: Slot, answer: str, turn_id: str | None) -> None:
    """The answer, for the next lookups and as something the person said. A fault costs the answer and never the turn."""
    log.info("bridge: answered slot=%s wish=%s", slot.name, bool(answer))
    if not answer:
        return
    try:
        store = Items.for_app(app)
        new = (await store.slot(slot.name)).answer.casefold() != answer.casefold()
        await store.answered(slot.name, answer)
        if new and getattr(app.state.settings, "shared_memory", False):
            from app.local import memory_service

            await memory_service.remember(app, f"{slot.kept_as}: {answer}", source_turn_id=turn_id)
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("bridge: an answer was not kept error=%s", type(exc).__name__)


def unanswered(slot: Slot) -> None:
    log.info("bridge: not answered slot=%s", slot.name)


def noted(answer: str, *, again: bool = False) -> str:
    if not answer:
        return "Okay, I'll choose."
    return f"Got it, {answer}. I'm looking with that." if again else f"Got it, {answer}."
