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

What an answer offers at its end ("want me to point out your best free stretch?") is an open offer of the conversation
(companion/state.py: offer, intent, args), so a yes gets exactly that: the free stretch, help with making room, or the day.
A chat reads its times in figures and a spoken turn hears them in words (render.py), from the same facts.
"""

from __future__ import annotations

import contextvars
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from app.local import assembled, cards, companion, tenancy
from app.local.context import device_zone, zone
from app.local.tools import apple, builtin
from app.local.tools.runtime import ToolOutcome, ToolResult
from app.local.voice.apple_dialog import UNSAYABLE, AppleDialog
from app.local.voice.reminder_dialog import _iso_utc
from app.local.voice.reminder_store import KIND_REMINDER, ReminderStore
from app.local.week import overview as facts
from app.local.week import ranges, speech
from app.local.week import travel as routing
from app.local.week.ranges import Span

log = logging.getLogger("app.local.week.route")

ROUTE = "week"
MEMORY_S = 300.0
MODE_WEEK, MODE_DAY, MODE_FREE, MODE_AFTER, MODE_CHANGE, MODE_YES = "week", "day", "free", "after", "change", "yes"
OFFER_ROOM, OFFER_FREE, OFFER_DAY = "room", "free_stretch", "day"      # what an answer may offer at its end

@dataclass(frozen=True)
class Read:
    """What the read hands the answer: the facts, the entries as shown (for the card), the span, the
    entries as facts, the reminders due, the sources not read, and the trips asked in the background."""

    overview: dict
    events: tuple
    span: Span
    facts: tuple = ()
    due: tuple = ()
    missing: tuple = ()
    truncated: bool = False
    tasks: tuple = ()


def _settings(app):
    return getattr(getattr(app, "state", None), "settings", None)


def _now(app) -> datetime:
    return assembled.now_of(app)


def _tz(app) -> tzinfo:
    return zone(device_zone(_settings(app)))


# ── which questions are the person's own week ──────────────────────────────────────────────
# A question is taken only when the sentence is about the person's own week: "I" with busy or free, or
# "my" week, schedule, calendar, agenda, plans or diary as its subject. Whole-sentence patterns only: a
# week word found elsewhere in a sentence is not enough ("the weather this week" is not theirs).

ASK: contextvars.ContextVar[str | None] = contextvars.ContextVar("week_ask", default=None)
"""The conversation the words come from while a chat asks: "ask:<thread>". None for voice, where the
voice session is the conversation."""

_LEAD = r"^(?:(?:hey|hi|ok|okay|so|and|well|then|please|vox|be honest|honestly|tell me|quick question|just|also|um)[ ,]+)*"
_SUBJ = r"(?:my|our) (?:(?:upcoming|coming|next|this|following) )?(?:week|schedule|calendar|agenda|plans|diary)(?: (?:week|schedule|calendar|agenda|plans|diary))?"
_SUBJ_SHORT = r"(?:my|our) (?:(?:upcoming|coming|next|this|following) )?(?:week|schedule|calendar|agenda|plans|diary)"
_WHEN = r"(?:(?:this|next|coming|upcoming|following) week|(?:next|coming) (?:seven|7) days|the (?:upcoming|coming|next|this) week)"
_BUSY = r"(?:busy|packed|full|light|heavy|booked|empty|free|slammed|crazy|hectic|loaded|jammed|overbooked)"
_ASKS = [
    # am I busy next week, are we booked up this week
    re.compile(_LEAD + r"(?:am i|are we|will i|will we|am i going to be|are we going to be)(?: really| still)? "
               r"(?:busy|free|booked|packed|full|swamped|available|tied up|slammed|overbooked)(?: up)? "
               r"(?:in |during |for |on )?" + _WHEN + r"$"),
    # how busy am I this week; how full is my week next week
    re.compile(_LEAD + r"how (?:busy|full|packed|booked|light|loaded) (?:am i|are we)(?: " + _WHEN + r")?$"),
    re.compile(_LEAD + r"how (?:busy|full|packed|booked|light|loaded) (?:is|are) " + _SUBJ_SHORT + r"(?: " + _WHEN + r")?$"),
    # is my week too packed; is my schedule full next week (also "Be honest, is my week too packed?")
    re.compile(_LEAD + r"(?:is|are|will) " + _SUBJ_SHORT + r"(?: (?:too|really|very|super|pretty|so))? " + _BUSY
               + r"(?: " + _WHEN + r")?$"),
    # what's next week looking like; what's my week looking like; how does my upcoming week schedule look
    re.compile(_LEAD + r"(?:what's|what is|how's|how is|how does|what does|how will|how do|what will|what do) "
               r"(?:the |my |our )?(?:(?:upcoming|coming|next|this|following) )?(?:week|seven days|7 days)"
               r"(?: (?:schedule|calendar|agenda|plans|diary))?"
               r"(?: (?:look|looks|looking|like|shape up|shaping up|going))*(?: (?:for me|for us))?"
               r"(?: (?:for|on|in))?(?: " + _WHEN + r")?$"),
    # what's on my calendar for next week; anything on my agenda; how's my schedule looking
    re.compile(_LEAD + r"(?:what|show me|give me|tell me|do i have|anything|any|is there|are there|how's|how is|how does|whats)\b"
               r".{0,40}?\b" + _SUBJ + r"\b.*$"),
    # an overview of my week
    re.compile(_LEAD + r"(?:give me|show me|tell me|i want|can i get|can you give me|what's|what is) (?:an? |the )?"
               r"(?:overview|picture|rundown|summary|breakdown|snapshot|lowdown|look|run down) of " + _SUBJ + r"\b.*$"),
    # do I have anything this week; what do I have next week
    re.compile(_LEAD + r"(?:do i have|have i got|what do i have|what have i got|anything on)\b.*" + _WHEN + r"$"),
]
_FREE_ASKS = [
    # when am I free next week; am I free this week; any free time in my week
    re.compile(_LEAD + r"(?:when (?:am|are) (?:i|we) free|(?:am|are) (?:i|we) free|do i have (?:any )?free (?:time|slots?|blocks?)"
               r"|is there (?:any )?free (?:time|slots?|blocks?) (?:in|during) (?:my|our)"
               r"|any free (?:time|slots?|blocks?) (?:in|during) (?:my|our)).*?" + _WHEN + r"$"),
]

_CHANGE_VERB = re.compile(r"\b(?:move|moving|reschedule|postpone|shift|push|change|cancel|delete|remove)\b")
_NOT_CALENDAR = re.compile(r"\b(?:reminders?|timers?|alarms?|lists?|notes?|tasks?|routines?|songs?|music|shopping)\b")
_EVENT_NAMED = re.compile(r"\b(?:events?|meetings?|appointments?)\b")
_DAY = r"(?:today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_THAT_TO_DAY = re.compile(r"\b(?:that|it|this|them)\b.*\bto " + _DAY + r"\b")
_YES = re.compile(r"^(?:(?:yes|yeah|yep|sure|please|ok|okay|absolutely|definitely)(?:[ ,]+(?:please|help me(?: with (?:that|it))?|do(?: that| it)?|go ahead|that would (?:be great|help)|make room))*|help me(?: with (?:that|it))?(?: make room(?: in it)?)?|(?:make|find) (?:some |me )?room(?: in it)?)$")
_HONEST = re.compile(r"\bhonest(?:ly)?\b|\btoo (?:packed|busy|full|much|heavy)\b|\boverbooked\b|\bwhat do you think\b")
_AFTER = re.compile(r"^(?:(?:and|so|but) )?(?:(?:what|how) about )?the (?:week after(?: that)?|following week)$")
_DAY_FOLLOW = re.compile(r"^(?:(?:and|so|but) )?(?:(?:what|how) about |on )(?P<day>" + _DAY + r")$")
_DAY_LEAD = re.compile(r"^(?:and|so|but) (?P<day>" + _DAY + r")$")
_FREE_FOLLOW = re.compile(r"^(?:(?:and|so) )?(?:when (?:am|are) (?:i|we) free|(?:am|are) (?:i|we) free"
                          r"|(?:any )?free (?:time|slots?|blocks?)|what about (?:the )?free time)(?: (?:then|after that|later))?$")
_SAME_TIME = 120.0   # seconds: a read that starts a moment after the question still names the same span


def _words(text: str) -> str:
    """The sentence in lower case, one line, without the ending mark."""
    return " ".join((text or "").replace("\u2019", "'").lower().split()).rstrip("?!. ")


def reading(words: str) -> tuple[str, str] | None:
    """(range, kind) when the sentence asks about the person's own week, else None. The kind is "free" or
    "week". Pure: no clock and no memory."""
    label = ranges.range_of(words)
    if label is None and ("week" not in words or re.search(rf"\b{_DAY}\b|\btonight\b", words)):
        return None                             # "what's on my calendar today?" is a question about a day
    if any(p.match(words) for p in _FREE_ASKS):
        return label or ranges.NEXT_7, "free"
    if any(p.match(words) for p in _ASKS):
        return label or ranges.NEXT_7, "week"
    return None


def _change(words: str) -> bool:
    """Move or cancel, only for a named event, or "that/it" going to a day. Never for a reminder, timer, list
    or the like."""
    if _NOT_CALENDAR.search(words) or not _CHANGE_VERB.search(words):
        return False
    return bool(_EVENT_NAMED.search(words) or _THAT_TO_DAY.search(words))


def follow(words: str) -> tuple[str, str | None] | None:
    """A follow-up to the last week answer: (mode, the day's name or None), or None. Pure. The caller holds it
    only when the last answer was a week and nothing else was asked since."""
    if _YES.match(words):
        return MODE_YES, None
    if _change(words):
        return MODE_CHANGE, None
    if _AFTER.match(words):
        return MODE_AFTER, None
    found = _DAY_FOLLOW.match(words) or _DAY_LEAD.match(words)
    if found:
        return MODE_DAY, found["day"]
    if _FREE_FOLLOW.match(words):
        return MODE_FREE, None
    return None


# ── memory: per tenant and conversation, five minutes, cleared by any other question ─────────

def _held(app) -> dict:
    found = getattr(app.state, "week_held", None)
    if found is None:
        found = app.state.week_held = {}
    return found


def _key() -> str | None:
    """The conversation: the chat's thread while a chat asks, else the voice session. None when neither."""
    if (key := ASK.get()) is not None:
        return key
    try:
        from app.local.voice.host import current_session  # lazy: the host imports the turn router
        session = current_session()
    except Exception:  # noqa: BLE001 - no session (a request, a test): no memory
        return None
    sid = getattr(session, "session_id", "") if session is not None else ""
    return f"voice:{sid}" if sid else None


def _memory(app) -> dict | None:
    key = _key()
    if key is None:
        return None
    held = _held(app).get((tenancy.current_tenant(), key))
    if held is None or not held["last"] or time.monotonic() - held["at"] > MEMORY_S:
        return None
    return held


def _remember(app, span: Span, offer: str = "", day: str = "") -> None:
    """The span that the last answer was about, and what it offered: an open offer of the conversation, or none any more."""
    key = _key()
    if offer:
        companion.offer(offer, ROUTE, {"day": day}, key=key)
    else:
        companion.withdrawn(ROUTE, key=key)
    if key is None:
        return
    every, at = _held(app), time.monotonic()
    for old in [k for k, v in every.items() if at - v["at"] > MEMORY_S]:
        del every[old]
    every[(tenancy.current_tenant(), key)] = {"span": span, "at": at, "last": True}


def forget(app, key: str | None = None) -> None:
    """Something else was asked in this conversation: the week answer is no longer what it goes on from."""
    key = key if key is not None else _key()
    companion.withdrawn(ROUTE, key=key)
    if key is None:
        return
    held = _held(app).get((tenancy.current_tenant(), key))
    if held is not None:
        held["last"] = False


def plan(app, text: str) -> tuple[str, Span] | None:
    """What the words ask and the span they are about, or None. Pure but for the clock and the memory."""
    words = _words(text)
    if not words:
        return None
    now, tz = _now(app), _tz(app)
    last = _memory(app)
    if last is not None:
        found = follow(words)
        if found is not None:
            mode, name = found
            span = last["span"]
            if mode == MODE_YES:                # a yes to what was offered, and to nothing else
                offer = companion.offered(ROUTE, key=_key())
                if offer is None:
                    return None
                if offer["offer"] in (OFFER_ROOM, OFFER_FREE):
                    return MODE_YES, span
                mode, name = MODE_DAY, offer["args"].get("day") or ""
                if not name:
                    return None
            if mode == MODE_CHANGE:
                return MODE_CHANGE, span
            if mode == MODE_AFTER:
                return MODE_AFTER, ranges.after(span)
            if mode == MODE_DAY:
                day = ranges.one_day(now, tz, name.lower(), span)
                if day is not None:
                    return MODE_DAY, day
                return None
            return MODE_FREE, span
    found = reading(words)
    if found is None:
        return None
    label, kind = found
    return (MODE_FREE if kind == "free" else MODE_WEEK), ranges.named(now, tz)[label]


def only_words(app, text: str) -> bool:
    """An opinion, help, or a no: said in words, without the list of the whole week under it."""
    words = _words(text)
    return _HONEST.search(words) is not None or _YES.match(words) is not None or _change(words)


def match(app, text: str) -> dict | None:
    """The arguments of apple.calendar_events for the span the words ask about. Any other question clears the
    memory of the week."""
    found = plan(app, text)
    if found is None:
        forget(app)
        return None
    _, span = found
    return {"start": _iso_utc(span.start), "end": _iso_utc(span.end)}


def _label(app, now: datetime, tz: tzinfo, start: datetime, end: datetime) -> str:
    def same(a: Span) -> bool:
        return abs(a.start.timestamp() - start.timestamp()) < _SAME_TIME and abs(a.end.timestamp() - end.timestamp()) < _SAME_TIME

    for label, span in ranges.named(now, tz).items():
        if same(span):
            return label
    last = _memory(app)
    if last is not None and same(ranges.after(last["span"])):
        return ranges.AFTER
    return ranges.ONE_DAY if end - start <= timedelta(days=1) else ranges.OTHER


def _ev(e) -> facts.Ev:
    return facts.Ev(e.id, e.title, e.calendar, e.start, e.end, e.all_day, place=e.place, online=e.online,
                    recurring=e.recurring, tentative=e.tentative)


def _overview(events: tuple, span: Span, *, now: datetime, tz: tzinfo, due: tuple, missing: tuple,
              truncated: bool) -> dict:
    """The facts, with the trips known by now. Trips are never waited for here: a trip not back yet is
    simply not in the answer."""
    from_home, between = routing.known(events)
    return facts.build(events, span, now=now, tz=tz, travel=from_home, pairs=between, due=due,
                       missing=missing, truncated=truncated)


def overview_of(app, read: Read) -> dict:
    """The week as it stands now: the facts, plus any trip that has come back since the read."""
    return _overview(read.facts, read.span, now=_now(app), tz=_tz(app), due=read.due, missing=read.missing,
                     truncated=read.truncated)


async def _due(app, span: Span, tz: tzinfo) -> tuple[list[dict], list[str]]:
    """The reminders due in the span: VoxScribe's own, and the open ones in Apple Reminders. A read that
    fails is named in `missing`, never guessed at. Titles go through the same gate as the events."""
    dialog = AppleDialog(app)

    def title(text: str | None) -> str:
        text = (text or "").strip() or speech.NO_TITLE
        return text if dialog.speakable(f"At noon, {text}.") else UNSAYABLE

    due: list[dict] = []
    missing: list[str] = []
    try:
        for item in await ReminderStore.for_voice(app).list_scheduled(KIND_REMINDER):
            if span.start <= item.fire_at < span.end:
                due.append({"id": f"voxscribe:{item.id}", "title": title(item.text), "source": "voxscribe",
                            "due": item.due_at})
    except Exception:  # noqa: BLE001 - named in sources_missing, the week goes on
        log.warning("week: own reminders not read")
        missing.append("reminders")
    try:
        found = await apple.executor(app, builtin.APPLE_REMINDERS)({})
        for row in found.items:
            moment = row.due
            if moment is None:
                continue
            if isinstance(moment, datetime):
                if not span.start <= moment < span.end:
                    continue
                when = moment.astimezone(tz).isoformat()
            else:
                if not span.start.astimezone(tz).date() <= moment < span.end.astimezone(tz).date():
                    continue
                when = moment.isoformat()
            due.append({"id": f"apple:{row.id}", "title": title(row.title), "source": "apple", "due": when})
    except Exception:  # noqa: BLE001 - named in sources_missing, the week goes on
        log.warning("week: apple reminders not read")
        if "reminders" not in missing:
            missing.append("reminders")
    return due, missing


async def execute(app, args: dict) -> ToolResult:
    """The calendar read, the reminders due, then the facts. Trips are started here and never waited for: the
    answer is made from what is known now, and the chat adds the trips that come back in time."""
    result = await apple.executor(app, builtin.APPLE_EVENTS)(args)
    now, tz = _now(app), _tz(app)
    shown = AppleDialog(app)._sayable(list(result.items))     # titles through the gate, each entry once
    events = [_ev(e) for e in shown]
    start = datetime.fromisoformat(args["start"]).astimezone(tz)
    end = datetime.fromisoformat(args["end"]).astimezone(tz)
    span = Span(start, end, _label(app, now, tz, start, end))
    truncated = bool(result.fields.get("more"))
    due, missing = await _due(app, span, tz)
    tasks = routing.begin(app, events)              # the trips go on in the background, nothing waits
    ov = _overview(tuple(events), span, now=now, tz=tz, due=tuple(due), missing=tuple(missing), truncated=truncated)
    log.info("week: read status=%s events=%d due=%d missing=%d", ov["status"], len(events), len(due), len(missing))
    return ToolResult(fields=result.fields, ref=result.ref,
                      items=(Read(ov, tuple(shown), span, facts=tuple(events), due=tuple(due), missing=tuple(missing),
                                  truncated=truncated, tasks=tuple(tasks)),))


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
    ov = overview_of(app, read)
    log.info("week: said mode=%s status=%s", mode, ov["status"])
    channel = speech.CHAT if ASK.get() is not None else speech.VOICE       # a chat reads it, a spoken turn hears it
    if mode == MODE_CHANGE:
        return speech.changed()
    _card(app, read, tz)
    if mode == MODE_FREE:
        return speech.free(ov, span, now=now, tz=tz, channel=channel)
    if mode == MODE_DAY:
        return speech.day(ov, span, now=now, tz=tz, channel=channel)
    if mode == MODE_YES:
        offer = companion.offered(ROUTE, key=_key())
        _remember(app, span)                # the offer is taken: a second yes is a yes to nothing
        what, pick = _priority(app)
        say_it = speech.free_stretch if offer is not None and offer["offer"] == OFFER_FREE else speech.room
        return say_it(ov, now=now, tz=tz, channel=channel, what=what, pick=pick)
    honest = _HONEST.search(_words(text)) is not None
    if ov["status"] != "unavailable":
        day = speech.offered_day(ov, now=now, tz=tz)
        if honest:
            _remember(app, span, (OFFER_ROOM if speech.room_offered(ov) else OFFER_FREE) if ov["status"] in ("ok", "partial") else "")
        else:
            _remember(app, span, OFFER_DAY if day else "", day)
    return speech.honest(ov, span, now=now, tz=tz, channel=channel) if honest else speech.week(ov, span, now=now, tz=tz, channel=channel)


def _priority(app) -> tuple[str, int]:
    """(one project of theirs that free time would suit, which wording), from what is held about them: no database. Empty when none is known."""
    try:        # read when a yes is answered: about_me brings the profile and the companion together
        from app.local import about_me

        return about_me.priority(app)
    except Exception as exc:  # noqa: BLE001 - the free time is said without it
        log.warning("week: no priority was found error=%s", type(exc).__name__)
        return "", 0


__all__ = ["MODE_AFTER", "MODE_CHANGE", "MODE_DAY", "MODE_FREE", "MODE_WEEK", "ROUTE", "Read", "execute",
           "match", "overview_of", "plan", "say"]
