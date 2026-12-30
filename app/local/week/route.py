"""The week overview in a turn (VOX-ANS-008): the rule that takes the question, its follow-ups, and the
tool's steps. Voice and chat call the same functions.

The question is a local tool (turns/local_tools.py, route "week"). It reads the calendar through the
existing record apple.calendar_events, the same executor the apple route and the brief use, so the
read is audited once and the helper is asked once. The facts are then computed in code
(overview.py) and said from templates (speech.py).

    words                                                 span
    "how does my upcoming week look", "am I busy this week",
    "what's next week looking like"                       next 7 days, next week, this week (by rule)
    "what about Thursday?"                                that day, in the last answer's week
    "when am I free?"                                     the free times of the last answer's span
    "and the week after?"                                 the seven days after it
    "move that to Friday"                                 said plainly: nothing is changed (M4)

Only what the last answer named is kept, for fifteen minutes, in the voice session (or in the process
when there is none). Nothing is written to memory or to history.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from app.local import assembled, cards
from app.local.context import device_zone, zone
from app.local.tools import apple, builtin
from app.local.tools.runtime import ToolOutcome, ToolResult
from app.local.voice.apple_dialog import AppleDialog
from app.local.voice.calendar_words import plain
from app.local.voice.reminder_dialog import _iso_utc
from app.local.week import overview as facts
from app.local.week import ranges, speech
from app.local.week import travel as routing
from app.local.week.ranges import Span

log = logging.getLogger("app.local.week.route")

ROUTE = "week"
MEMORY_S = 900.0
MODE_WEEK, MODE_DAY, MODE_FREE, MODE_AFTER, MODE_CHANGE = "week", "day", "free", "after", "change"

_CUE = re.compile(
    r"\b(?:look|looks|looking|busy|busiest|full|free|overview|picture|load|packed|lightest|heavy|like"
    r"|how\s+(?:is|does|busy|full)|how'?s)\b", re.I)
_CHANGE = re.compile(r"\b(?:move|moving|reschedul\w*|postpone\w*|shift|push|change|cancel|delete|remove)\b", re.I)
_THAT = re.compile(r"\b(?:that|this|it|them|one|event|meeting|appointment|entry)\b", re.I)
_AFTER = re.compile(r"\b(?:the\s+)?(?:week\s+after(?:\s+that)?|following\s+week)\b", re.I)
_FREE = re.compile(
    r"\b(?:(?:am|are)\s+(?:i|we)\s+free|when\s+(?:am|are)\s+(?:i|we)\s+free|free\s+(?:time|slots?|blocks?|windows?)"
    r"|any\s+(?:free|open)\s+(?:time|slots?|blocks?))\b", re.I)
_ONE_DAY = re.compile(
    r"^\W*(?:(?:and|so|but|okay|ok|then)\s+)?(?:(?:what|how)\s+about\s+|(?:what(?:'s|\s+is)?\s+)?on\s+)?"
    r"(?P<day>today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\W*$", re.I)
_SAME_TIME = 120.0   # seconds: a read that starts a moment after the question still names the same span


@dataclass(frozen=True)
class Read:
    """What the read hands the answer: the facts, the entries as shown, and the span."""

    overview: dict
    events: tuple
    span: Span


def _settings(app):
    return getattr(getattr(app, "state", None), "settings", None)


def _now(app) -> datetime:
    return assembled.now_of(app)


def _tz(app) -> tzinfo:
    return zone(device_zone(_settings(app)))


def _slot() -> dict:
    """The voice session's own store for the last answer; one per process when there is no session."""
    try:
        from app.local.voice.host import current_session  # lazy: the host imports the turn router
        session = current_session()
    except Exception:  # noqa: BLE001 - no session (a chat request, a test): the process store
        session = None
    if session is None:
        return _LOOSE
    slot = getattr(session, "week_last", None)
    if slot is None:
        slot = {}
        session.week_last = slot
    return slot


_LOOSE: dict = {}


def _memory() -> Span | None:
    slot = _slot()
    last = slot.get("last")
    if last is None or time.monotonic() - last["at"] > MEMORY_S:
        return None
    return last["span"]


def _remember(span: Span) -> None:
    _slot()["last"] = {"span": span, "at": time.monotonic()}


def plan(app, text: str) -> tuple[str, Span] | None:
    """What the words ask and the span they are about, or None. Pure, but for the clock and the last answer."""
    words = plain(text or "")
    if not words:
        return None
    now, tz = _now(app), _tz(app)
    last = _memory()
    if last is not None:
        if _CHANGE.search(words) and _THAT.search(words):
            return MODE_CHANGE, last
        if _AFTER.search(words):
            return MODE_AFTER, ranges.after(last)
        match = _ONE_DAY.match(words)
        if match:
            day = ranges.one_day(now, tz, match["day"].lower(), last)
            if day is not None:
                return MODE_DAY, day
        if _FREE.search(words) and ranges.range_of(words) is None:
            return MODE_FREE, last
    label = ranges.range_of(words)
    if label is not None and _CUE.search(words):
        return MODE_WEEK, ranges.named(now, tz)[label]
    return None


def match(app, text: str) -> dict | None:
    """The arguments of apple.calendar_events for the span the words ask about."""
    found = plan(app, text)
    if found is None:
        return None
    _, span = found
    return {"start": _iso_utc(span.start), "end": _iso_utc(span.end)}


def _label(now: datetime, tz: tzinfo, start: datetime, end: datetime) -> str:
    def same(a: Span) -> bool:
        return abs(a.start.timestamp() - start.timestamp()) < _SAME_TIME and abs(a.end.timestamp() - end.timestamp()) < _SAME_TIME

    for label, span in ranges.named(now, tz).items():
        if same(span):
            return label
    last = _memory()
    if last is not None and same(ranges.after(last)):
        return ranges.AFTER
    return ranges.ONE_DAY if end - start <= timedelta(days=1) else ranges.OTHER


def _ev(e) -> facts.Ev:
    return facts.Ev(e.id, e.title, e.calendar, e.start, e.end, e.all_day)


async def execute(app, args: dict) -> ToolResult:
    """The calendar read, then the facts. Travel is asked only for in-person entries, within its budget."""
    result = await apple.executor(app, builtin.APPLE_EVENTS)(args)
    now, tz = _now(app), _tz(app)
    shown = AppleDialog(app)._sayable(list(result.items))     # titles through the gate, each entry once
    events = [_ev(e) for e in shown]
    start = datetime.fromisoformat(args["start"]).astimezone(tz)
    end = datetime.fromisoformat(args["end"]).astimezone(tz)
    span = Span(start, end, _label(now, tz, start, end))
    travel = await routing.estimates(app, [e for e in events if e.kind == "in_person"])
    truncated = bool(result.fields.get("more"))
    ov = facts.build(events, span, now=now, tz=tz, travel=travel, truncated=truncated)
    log.info("week: read status=%s events=%d travel=%d", ov["status"], len(events), len(travel))
    return ToolResult(fields=result.fields, ref=result.ref, items=(Read(ov, tuple(shown), span),))


def _card(app, read: Read, tz: tzinfo) -> None:
    items = [cards.AgendaItem(title=e.title or speech.NO_TITLE, start=e.start, end=e.end, allDay=e.all_day,
                              calendar=e.calendar or None) for e in read.events[:cards.MOST]]
    cards.show(cards.Agenda(timeZone=str(getattr(tz, "key", "") or tz), items=items,
                            more=len(read.events) > cards.MOST or read.overview["status"] == "partial"), app)


def say(app, text: str, outcome: ToolOutcome) -> list[str]:
    """What is said: from the facts of the read, in the mode the words ask. The chat gets the same entries as a card."""
    if not outcome.executed or not outcome.items or not isinstance(outcome.items[0], Read):
        return [speech.UNAVAILABLE]
    read = outcome.items[0]
    now, tz = _now(app), _tz(app)
    found = plan(app, text) or (MODE_WEEK, read.span)
    mode, span = found
    log.info("week: said mode=%s status=%s", mode, read.overview["status"])
    if mode == MODE_CHANGE:
        return speech.changed()
    _card(app, read, tz)
    if mode == MODE_FREE:
        return speech.free(read.overview, span, now=now, tz=tz)
    if mode == MODE_DAY:
        return speech.day(read.overview, span, now=now, tz=tz)
    if read.overview["status"] != "unavailable":
        _remember(span)
    return speech.week(read.overview, span, now=now, tz=tz)


__all__ = ["MODE_AFTER", "MODE_CHANGE", "MODE_DAY", "MODE_FREE", "MODE_WEEK", "ROUTE", "execute", "match", "plan",
           "say"]
