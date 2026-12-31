"""The morning brief and the weekly review (VOX-AGT-016, VOX-AGT-018): facts in, lines out, by rule.

    make(app, kind=, origin=)   gather the facts, assemble, store, tell the tenant's app
    refresh(app, brief)         read the calendar again for a brief that is opened an hour later
    day(facts, passes)          the lines of the morning brief. Pure
    week(facts, passes)         the weekly review. Pure

The priorities, the fields of the briefing and what is said in the morning are made from the same facts in
briefing.py, and kept in the same row.

No model takes part: which lines there are, their order and their words are decided here, so a brief
says nothing that is not in a record or a source, and it works with every model stopped.

A line has points: for what it is and how late, for the rank of the priority it is about, for a person
who matters. The three with the most are told after the first event of the day. Words from
outside (a title, a sender, a subject) are cut, freed of addresses and numbers to call, and put to the
response gate; a line it refuses is replaced by one that names only the kind and the hour.
"""
from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from app.local import assembled
from app.local.agents import records as runs
from app.local.agents.store import AgentStore
from app.local.chief_of_staff import context, sources, triage
from app.local.chief_of_staff.commitments import BY_PERSON, DONE, I_OWE, Commitment, Commitments
from app.local.chief_of_staff.context import WorkingContext
from app.local.chief_of_staff.store import DAY, REQUEST, Brief, ChiefStore
from app.local.voice import reminder_store as rs
from app.local.voice import spoken_time as st

log = logging.getLogger("app.local.chief_of_staff.brief")

MOST_ALOUD = 3
AIM_WORDS, MAX_WORDS = 75, 225              # 30 and 90 seconds at 150 words a minute
MAX_LINES = 40
LONG_WAIT_DAYS = 7
SOON_DAYS = 3                               # a promise due this soon is worth knowing today

NOTICE, EVENT, REMINDER, COMMITMENT, APPROVAL, MAIL, AGENTS, WEATHER = (
    "notice", "event", "reminder", "commitment", "approval", "mail", "agents", "weather")
TASK, ROUTINE, NUDGE = "task", "routine", "nudge"
_ORDER = (NOTICE, EVENT, REMINDER, COMMITMENT, TASK, APPROVAL, MAIL, ROUTINE, AGENTS, NUDGE, WEATHER)
REFRESH_AFTER = timedelta(hours=1)          # a brief opened later than this reads the calendar again
_WEEKLY = (sources.CALENDAR, sources.MAIL, sources.WEATHER)     # the review takes no held nudge out of its queue

# Points. Late beats due today, which beats what only waits.
_LATE, _DUE_TODAY, _APPROVAL, _MAIL_NOW, _WAIT_LATE, _REMINDER, _FAILED = 60, 50, 45, 42, 40, 32, 30
_SOON, _EVENT, _LONG_WAIT, _FINISHED, _NO_DAY, _MAIL_TODAY, _WEATHER = 22, 20, 18, 12, 11, 8, 1
_FOUND, _HELD = 14, 15
_MOST_LATE = 10                             # one more for each day, up to this
_PRIORITY = (30, 25, 20, 15, 10)            # by rank
_PERSON = 15
_ALOUD_FROM = 10                            # fewer points are not said aloud


@dataclass(frozen=True)
class Line:
    kind: str
    source: str                             # where the fact came from, for the screen
    text: str
    say: str
    neutral: str                            # when the gate refuses the words
    points: int = 0
    ref: str | None = None
    detail: str = ""                        # "Due today"
    why: str = ""                           # why it is in the brief
    at: datetime | None = None


@dataclass(frozen=True)
class Facts:
    now: datetime
    tz: tzinfo
    context: WorkingContext = WorkingContext()
    readings: sources.Readings = field(default_factory=sources.Readings)
    reminders: Sequence[rs.Item] = ()
    commitments: Sequence[Commitment] = ()      # in force
    closed: Sequence[Commitment] = ()           # the last week's, for the weekly review
    approvals: Sequence[runs.Proposal] = ()
    runs: Sequence[runs.Run] = ()               # those that ended since the last brief
    notices: Sequence[str] = ()                 # scheduled work that did not do its work
    unread: Sequence[str] = ()                  # the engine's own records that could not be read

    @property
    def today(self) -> date:
        return self.now.astimezone(self.tz).date()


# ── words ────────────────────────────────────────────────────────────────────

_REACH = re.compile(r"https?://\S+|www\.\S+|\S+@\S+\.\S+|\b[\w-]+\.(?:com|net|org|io|co|info|biz|ru|xyz|top)(?:/\S*)?\b"
                    r"|\+?\d[\d\s().-]{7,}\d", re.IGNORECASE)


def outside(text: str, most: int = 90) -> str:
    """Words from outside as one short line with nothing in it to visit, write to or call."""
    plain = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in unicodedata.normalize("NFC", text)
                    if unicodedata.category(c) != "Cf")
    plain = " ".join(_REACH.sub(" ", plain).split()).strip(" .,:;-")
    if len(plain) > most:
        plain = plain[:most].rsplit(" ", 1)[0].rstrip(" .,:;-") + "..."
    return plain


def _join(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def count_words(n: int, one: str, many: str | None = None) -> str:
    return f"{st.number_words(n) if n < 100 else n} {one if n == 1 else many or one + 's'}"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def due_words(due_on: date | None, today: date) -> str:
    """"due today", "two days late"; nothing when no day was said."""
    if due_on is None:
        return ""
    late = (today - due_on).days
    if late > 0:
        return f"{count_words(late, 'day')} late"
    noon = datetime.combine(due_on, time(12), UTC)
    return "due " + st.say_moment(noon, now=datetime.combine(today, time(12), UTC), tz=UTC).removesuffix(" at noon")


def commitment_words(c: Commitment) -> str:
    """"For Sam: send the slides", "From Priya: the lease"."""
    what = outside(c.what, 160)
    if not c.person:
        return _capital(what)
    return f"{'For' if c.direction == I_OWE else 'From'} {outside(c.person, 60)}: {what}"


def _sentence(*parts: str) -> str:
    text = ", ".join(p for p in parts if p)
    return text if text.endswith((".", "!", "?")) else text + "."


# ── the lines ────────────────────────────────────────────────────────────────


def _bonus(rank: int | None, person: bool) -> int:
    return (_PRIORITY[rank] if rank is not None else 0) + (_PERSON if person else 0)


def _events(facts: Facts, left: list[Line]) -> list[Line]:
    out = []
    for e in facts.readings.calendar.items:
        if e.end <= facts.now and e.end != e.start:
            continue
        verdict = triage.event(facts.context, e)
        clock = "all day" if e.all_day else st.say_clock(e.start, tz=facts.tz)
        when = clock if e.all_day else f"at {clock}"
        title = outside(e.title) or "An event with no title"
        line = Line(EVENT, "your calendar", title, _sentence(title, when), _sentence(f"You have an event {when}"),
                    _EVENT + _bonus(verdict.rank, verdict.person is not None), e.id, "All day" if e.all_day else "",
                    verdict.why, None if e.all_day else e.start)
        (left if verdict.level == triage.CAN_WAIT else out).append(line)
    return out


def _reminders(facts: Facts) -> list[Line]:
    out = []
    for item in facts.reminders:
        if item.kind != rs.KIND_REMINDER or not item.text:
            continue
        text, clock = outside(item.text, 160), st.say_clock(item.fire_at, tz=facts.tz)
        rank, person = context.priority_of(facts.context, item.text), context.person_in(facts.context, item.text)
        out.append(Line(REMINDER, "reminders", _capital(text), _sentence(f"A reminder at {clock}: {text}"),
                        f"You have a reminder at {clock}.", _REMINDER + _bonus(rank, person is not None), item.id,
                        "", "You asked to be reminded", item.fire_at.astimezone(facts.tz)))
    return out


def _commitments(facts: Facts, left: list[Line]) -> list[Line]:
    """What is late, due today or soon, and what was waited for too long, a line each. Those with no day
    are counted in one line; those due later are left out."""
    out, no_day = [], {True: 0, False: 0}
    for c in facts.commitments:
        mine, late, due = c.direction == I_OWE, c.days_late(facts.today), c.due_on == facts.today
        rank = context.priority_of(facts.context, c.what)
        person = context.person_named(facts.context, c.person)
        waited = 0 if mine or c.due_on else c.waiting_days(facts.today)
        soon = c.due_on is not None and facts.today < c.due_on <= facts.today + timedelta(days=SOON_DAYS)
        if c.due_on is None and waited <= LONG_WAIT_DAYS:
            no_day[mine] += 1
            continue
        if late > 0:
            points = (_LATE if mine else _WAIT_LATE) + min(late, _MOST_LATE)
        elif due:
            points = _DUE_TODAY if mine else _WAIT_LATE
        else:
            points = _SOON if soon else _LONG_WAIT
        when = due_words(c.due_on, facts.today)
        if waited > LONG_WAIT_DAYS:
            when = f"{count_words(waited, 'day')} waiting"
        text = commitment_words(c)
        line = Line(COMMITMENT, {"turn": "what you said", "typed": "what you wrote"}.get(c.source_kind, "a recording"),
                    text, _sentence(text, when), "You have a commitment.", points + _bonus(rank, person is not None),
                    c.id, _capital(when), "You promised this" if mine else "You are waiting for this")
        (out if late > 0 or due or soon or waited > LONG_WAIT_DAYS else left).append(line)
    if any(no_day.values()):
        parts = [f"{count_words(n, word, words)}" for n, word, words in (
            (no_day[True], "promise of yours", "promises of yours"),
            (no_day[False], "thing you're waiting for", "things you're waiting for")) if n]
        text = f"{_capital(_join(parts))} {'has' if sum(no_day.values()) == 1 else 'have'} no day set"
        out.append(Line(COMMITMENT, "your commitments", text, text + ".", text + ".", _NO_DAY,
                        why="Give them a day and they come up in time"))
    return out


def _approvals(facts: Facts) -> list[Line]:
    return [Line(APPROVAL, "approvals", outside(p.read_back, 200), _sentence(f"Waiting for your yes: {outside(p.read_back)}"),
                 "Something waits for your yes.", _APPROVAL, p.id, "", "It needs your yes", None)
            for p in facts.approvals]


def _mail(facts: Facts, left: list[Line]) -> list[Line]:
    out, today = [], 0
    for m in sorted(facts.readings.mail.items, key=lambda m: m.at, reverse=True):
        verdict = triage.mail(facts.context, m, facts.commitments)
        sender, subject = outside(m.sender, 60) or "Someone", outside(m.subject) or "no subject"
        line = Line(MAIL, "your mail", f"{sender}: {subject}", _sentence(f"Mail from {sender}: {subject}"),
                    "You have a mail that matters.", _MAIL_NOW + _bonus(verdict.rank, verdict.person is not None),
                    m.id, "", verdict.why, m.at.astimezone(facts.tz))
        if verdict.level == triage.NOW:
            out.append(line)
        elif verdict.level == triage.TODAY:
            today += 1
        else:
            left.append(line)
    if today:
        text = f"{_capital(count_words(today, 'other mail'))} for today"
        out.append(Line(MAIL, "your mail", text, text + ".", text + ".", _MAIL_TODAY, why="Sent to you"))
    return out


def _agents(facts: Facts) -> list[Line]:
    out = []
    for run in facts.runs:
        request = outside(run.request)
        failed = run.state == runs.FAILED or run.error_code
        lead = "Could not finish" if failed else "Finished"
        out.append(Line(AGENTS, "your agents", f"{lead}: {request}", _sentence(f"{lead}: {request}"),
                        f"{lead} something you asked for.", _FAILED if failed else _FINISHED, run.id, "",
                        "You asked for this", run.finished_at))
    return out


def open_tasks(facts: Facts) -> list[sources.Task]:
    """Tasks that are due and are not already there as a promise."""
    promised = {c.source_ref for c in facts.commitments if c.source_ref}
    return [t for t in facts.readings.tasks.items if t.id not in promised]


def _tasks(facts: Facts) -> list[Line]:
    out = []
    for t in open_tasks(facts):
        late = (facts.today - t.due_on).days
        title, when = outside(t.title, 160) or "A task with no title", due_words(t.due_on, facts.today)
        points = (_LATE + min(late, _MOST_LATE) if late > 0 else _DUE_TODAY) - 2
        out.append(Line(TASK, "your tasks", title, _sentence(title, when), "You have a task due.",
                        points + _bonus(context.priority_of(facts.context, t.title), False), t.id, _capital(when),
                        "A task with a day"))
    return out


def _routines(facts: Facts) -> list[Line]:
    out = []
    for r in facts.readings.routines.items:
        name = outside(r.title, 60) or "A routine"
        failed = r.outcome == "failed"
        if not failed and not r.shown:
            continue
        text = f"{name}: it could not finish" if failed else f"{name}: {count_words(r.shown, 'new find')}"
        out.append(Line(ROUTINE, "your routines", text, text + ".", "A routine has a result.", _FAILED if failed else _FOUND,
                        r.routine, "", "You set up this routine", r.ended_at.astimezone(facts.tz)))
    return out


def _held(facts: Facts, told: list[Line]) -> list[Line]:
    """The held nudges, but not one about a record that already has its line."""
    there = {x.ref for x in told if x.ref}
    return [Line(NUDGE, "what was held for you", text, _sentence(text), "Something was held for you.", _HELD, n.ref, "",
                 "Kept for your brief")
            for n in facts.readings.nudges.items if n.ref not in there and (text := outside(n.message, 160))]


_NAMED = {sources.ROUTINES: "routine results", sources.NUDGES: "held nudges"}


def _missing_text(state: str, names: Sequence[str]) -> str:
    words = "I couldn't read your {}." if state == sources.FAILED else "Not connected: {}."
    return words.format(_join([_NAMED.get(n, n) for n in names]))


def _missing(readings: sources.Readings, unread: Sequence[str] = ()) -> list[dict]:
    lines = []
    for state in (sources.FAILED, sources.NOT_CONNECTED):
        names = readings.named(state) + (list(unread) if state == sources.FAILED else [])
        if names:
            lines.append({"sources": names, "state": state, "text": _missing_text(state, names)})
    return lines


# ── the two briefs ───────────────────────────────────────────────────────────


def _screen(line: Line, aloud: bool, passes: Callable[[str], bool]) -> dict:
    shown = asdict(line) | {"aloud": aloud, "at": line.at.isoformat() if line.at else None}
    if not passes(_sentence(line.text, line.detail)):
        shown |= {"text": line.neutral, "detail": "", "why": ""}
    kept = {k: shown[k] for k in ("kind", "source", "ref", "text", "detail", "why", "at", "aloud")}
    # What is said of it, for "tell me more".
    return kept | {"say": line.say if passes(line.say) else line.neutral} if aloud else kept


def _finish(lines: list[Line], left: list[Line], missing: list[dict], opening: list[Line], empty: str,
            passes: Callable[[str], bool]) -> tuple[dict, str]:
    """The stored body and the spoken version."""
    ranked = sorted((x for x in lines if x.points >= _ALOUD_FROM and x not in opening),
                    key=lambda x: (-x.points, x.at or datetime.max.replace(tzinfo=UTC), x.text))
    top = ranked[:MOST_ALOUD]
    said = [x.say if passes(x.say) else x.neutral for x in (*opening, *top)]
    failed = [m["text"] for m in missing if m["state"] == sources.FAILED]

    def spoken() -> str:
        more = len(lines) - len(top) - len(opening)
        rest = [f"{_capital(count_words(more, 'more thing'))} {'is' if more == 1 else 'are'} on the screen."] if more else []
        return " ".join([*said, *rest, *failed]) or empty

    while len(spoken().split()) > MAX_WORDS and len(said) > 1:
        said.pop()
    top_first = [*(x for x in opening if x.kind == NOTICE), *top]
    rest = sorted((x for x in lines if x not in top_first),
                  key=lambda x: (_ORDER.index(x.kind), x.at or datetime.min.replace(tzinfo=UTC), -x.points, x.text))
    body = {
        "lines": [_screen(x, x in top or x in opening, passes) for x in (*top_first, *rest)][:MAX_LINES],
        "leftOut": [_screen(x, False, passes) for x in left][:MAX_LINES], "leftOutCount": len(left),
        "missing": missing, "sentence": None if lines or failed else empty}
    return body, spoken()


def day(facts: Facts, passes: Callable[[str], bool]) -> tuple[dict, str]:
    left: list[Line] = []
    events = _events(facts, left)
    lines = [Line(NOTICE, "the engine", n, n, "Scheduled work did not run.", 0) for n in facts.notices]
    opening = list(lines)
    if events:
        first = min(events, key=lambda x: (x.at is None, x.at or facts.now))
        opening.append(first)
    lines += events + _reminders(facts) + _commitments(facts, left) + _tasks(facts) + _approvals(facts)
    lines += _mail(facts, left) + _routines(facts) + _agents(facts)
    lines += _held(facts, lines)
    lines += [Line(WEATHER, "the weather", text, text, "I can't show the weather.", _WEATHER) for text in facts.readings.weather.items]
    unseen = facts.readings.named(sources.NOT_CONNECTED)
    empty = "Nothing needs you today, from what I can see." if {sources.CALENDAR, sources.MAIL} & set(unseen) \
        else "Nothing needs you today."
    return _finish(lines, left, _missing(facts.readings, facts.unread), opening, empty, passes)


def week(facts: Facts, passes: Callable[[str], bool]) -> tuple[dict, str]:
    lines = []

    def add(kind_of: str, c: Commitment, points: int, detail: str) -> None:
        text = commitment_words(c)
        lines.append(Line(COMMITMENT, "commitments", text, _sentence(text, detail), "You have a commitment.", points,
                          c.id, _capital(detail), kind_of))

    done = [c for c in facts.closed if c.state == DONE]
    for c in facts.commitments:
        late, waited = c.days_late(facts.today), c.waiting_days(facts.today)
        if late > 0:
            add("Late", c, _LATE + min(late, 30), due_words(c.due_on, facts.today))
        elif c.direction != I_OWE and waited > LONG_WAIT_DAYS:
            add("Waiting for more than a week", c, _WAIT_LATE + min(waited, 15), f"{count_words(waited, 'day')} waiting")
        elif c.due_on is None:
            add("No day set", c, 0, "")
    for c in done:
        add("Done this week", c, 0, "you closed it" if c.closed_by == BY_PERSON else "its task is done")
    touched = [*(c.what for c in (*facts.commitments, *done)), *(e.title for e in facts.readings.calendar.items)]
    # Without the calendar, only the promises can be spoken for.
    nothing = "Nothing" if facts.readings.calendar.state == sources.OK else "No promise"
    for rank, priority in enumerate(facts.context.priorities):
        only = WorkingContext(priorities=(priority,))
        if not any(context.priority_of(only, text) is not None for text in touched):
            ask = f"{nothing} this week was about {priority}. Is it still a priority?"
            lines.append(Line(NOTICE, "your priorities", ask, ask, "One priority had nothing this week.",
                              _PRIORITY[rank]))
    opening = [Line(NOTICE, "commitments", *([f"You closed {count_words(len(done), 'commitment')} this week."] * 2),
                    "You closed commitments this week.")] if done else []
    unused = sources.Reading(sources.OK)
    missing = _missing(sources.Readings(calendar=facts.readings.calendar, mail=unused, weather=unused))
    return _finish([*opening, *lines], [], missing, opening, "There is nothing to review this week.", passes)


# ── gathering ────────────────────────────────────────────────────────────────


def now_and_zone(app) -> tuple[datetime, tzinfo]:
    clock = getattr(app.state, "clock", None)
    return (clock() if clock else datetime.now(UTC)), rs.zone(rs.device_zone(getattr(app.state, "settings", None)))


def gate_passes(app) -> Callable[[str], bool]:
    """Whether the response gate lets words be shown. With no answer they are not."""
    from voxscribe.session.ports import GATE_PASS

    from app.local.voice.adapters.gate_policy import CorePolicyGate, session_policy

    gate = CorePolicyGate(session_policy(app))

    def passes(text: str) -> bool:
        try:
            return gate.check(text, (), user_text="").decision == GATE_PASS
        except Exception:  # noqa: BLE001 - fail closed
            return False

    return passes


async def _read(name: str, work, default, unread: list[str]):
    """One of the engine's own records, within the time limit of a source. One that fails is named."""
    try:
        return await asyncio.wait_for(work, sources.TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - the brief goes on without it, and says so
        log.warning("brief: records=%s failed error=%s", name, type(exc).__name__)
        unread.append(name)
        return default


async def _gather(app, kind: str, since: datetime | None, notices: Sequence[str]) -> Facts:
    now, tz = now_and_zone(app)
    start = datetime.combine(now.astimezone(tz).date(), time(0), tz)
    end = datetime.combine(start.date() + timedelta(days=1), time(0), tz)
    if kind != DAY:
        start, end = start - timedelta(days=6), start + timedelta(days=1)
    commitments, agents = Commitments.for_app(app), AgentStore.for_app(app)
    settings = await ChiefStore.for_app(app).settings()
    since = max(since or now - timedelta(days=1), now - timedelta(days=3))
    unread: list[str] = []

    async def promises() -> list[Commitment]:
        await commitments.refresh()
        return await commitments.in_force()

    async def reminders() -> list:
        return await rs.ReminderStore.for_pool(app.state.store.pool).list_scheduled(rs.KIND_REMINDER)

    said, owed, pending, waiting, ran, readings = await asyncio.gather(
        _read("priorities", context.read(app), WorkingContext(), unread),
        _read("commitments", promises(), [], unread),
        _read("reminders", reminders(), [], unread),
        _read("approvals", agents.proposals(state=runs.WAITING), [], unread),
        _read("agents", agents.runs(), [], unread),
        sources.read_all(app, sources.Window(start, end, settings.place, since),
                         tuple(sources.SOURCES) if kind == DAY else _WEEKLY))
    facts = dict(now=now, tz=tz, notices=tuple(notices), context=said, commitments=owed, readings=readings,
                 unread=tuple(sorted(unread)))
    if kind != DAY:
        return Facts(**facts, closed=await commitments.closed_since(start))
    ended = [r for r in ran if r.finished_at and r.finished_at > since and r.state != runs.CANCELLED]
    return Facts(**facts, reminders=[i for i in pending if i.fire_at < end], approvals=waiting, runs=ended)


async def person_name(app) -> str:
    """What the person is called, as the engine's settings have it; empty when they chose no name."""
    try:
        return (await assembled.parts(app)).get("name") or ""
    except Exception:  # noqa: BLE001 - a greeting without the name, then
        return ""


async def _held_were_told(app, last: Brief) -> None:
    """What was held for the last brief is not held for this one again: that one was heard, or its day is over."""
    ids, held = last.body.get("heldIds"), getattr(app.state, "held_nudges", None)
    if ids and held is not None:
        try:
            await held.briefed(ids)
        except Exception as exc:  # noqa: BLE001 - told twice is better than no brief
            log.warning("brief: the held nudges were not marked error=%s", type(exc).__name__)


async def make(app, *, kind: str = DAY, origin: str = REQUEST) -> Brief:
    """Make one now and keep it."""
    from app.local.chief_of_staff import briefing, watch  # watch reads the engine's own state

    store = ChiefStore.for_app(app)
    notices, texts, since = [], [], None
    if kind == DAY:
        now, tz = now_and_zone(app)
        today, last = now.astimezone(tz).date(), await store.latest()
        notices, since = await watch.untold(app), await store.told_until(today)
        texts = [n.text for n in notices]
        if last is not None and last.for_day == today and last.heard_at is None:
            # Said once, but not in a brief that this one replaces before anybody heard it.
            texts += [x["text"] for x in last.body["lines"] if x["kind"] == NOTICE and x["text"] not in texts]
        elif last is not None:
            await _held_were_told(app, last)
    facts = await _gather(app, kind, since, texts)
    passes = gate_passes(app)
    body, spoken = (day if kind == DAY else week)(facts, passes)
    if kind == DAY:
        body |= briefing.structured(facts, body, passes)
        spoken = briefing.spoken(body, facts.now, facts.tz, await person_name(app))
    made = await store.keep(kind=kind, origin=origin, for_day=facts.today, made_at=facts.now, body=body, spoken=spoken)
    await watch.told(app, notices)
    log.info("brief: made id=%s kind=%s origin=%s lines=%d left_out=%d missing=%d", made.id, kind, origin,
             len(body["lines"]), body["leftOutCount"], len(body["missing"]))
    return made


async def refresh(app, last: Brief) -> Brief:
    """Today's brief with the calendar read again, when its figures are older than an hour. Nothing else is read
    again, and nobody is told: it is the same brief. A calendar that does not answer leaves it as it was, marked."""
    from app.local.chief_of_staff import briefing

    now, tz = now_and_zone(app)
    plan = last.body.get("schedule")
    if (last.kind != DAY or plan is None or last.for_day != now.astimezone(tz).date()
            or now - datetime.fromisoformat(plan["asOf"]) <= REFRESH_AFTER):
        return last
    start = datetime.combine(last.for_day, time(0), tz)
    reading = await sources.read_one(app, sources.CALENDAR, sources.Window(start, start + timedelta(days=1)))
    if reading.state != sources.OK:
        if plan["state"] != sources.OK or plan["stale"]:
            return last
        body, spoken = last.body | {"schedule": plan | {"stale": True}}, last.spoken
    else:
        unread: list[str] = []
        said = await _read("priorities", context.read(app), None, unread)
        if said is None:
            return last
        passes = gate_passes(app)
        body = briefing.refreshed(last.body, Facts(now=now, tz=tz, context=said,
                                                   readings=sources.Readings(calendar=reading)), passes)
        # A calendar that failed earlier has now answered.
        body["missing"] = [m | {"sources": left, "text": _missing_text(m["state"], left)} for m in body["missing"]
                           if (left := [n for n in m["sources"] if n != sources.CALENDAR])]
        body["missingSources"] = briefing.missing_of(body)
        body["status"] = "partial" if body["missingSources"] else "ok"
        spoken = briefing.spoken(body, now, tz, await person_name(app))
    return await ChiefStore.for_app(app).rewrite(last.id, body=body, spoken=spoken) or last
