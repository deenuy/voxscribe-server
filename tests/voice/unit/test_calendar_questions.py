"""One question about the person's own days, asked in six ways, from the words to the answer (VOX-TLS-011): the same tool with the
same days, the same entries in the same order, no reminder, and one honest sentence when the calendar cannot be read. Real: the
router, the rules, the tool runtime and the gate. The helper, the clock and the reply model are made up."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.local import gate
from app.local.tools import apple, audit, builtin
from app.local.tools.registry import tool_registry
from app.local.voice import apple_dialog as ad
from app.local.voice import calendar_rest
from app.local.voice.calendar_rest import CalendarRest
from app.local.voice.calendar_words import plain
from tests.voice.unit.apple_fakes import FakeHelper, event
from tests.voice.unit.reminder_fakes import ZONE
from tests.voice.unit.test_apple_dialog import NOT_OURS, Session

TZ = ZoneInfo(ZONE)
MONDAY = datetime(2026, 12, 28, 18, tzinfo=UTC)             # next week begins in the next year
SIX = ("What appointments do I have next week?", "Remind me on my upcoming appointments for next week.", "Remind me of my meetings next week.",
       "What's on my calendar next week?", "Walk me through my schedule for next week.", "Do I have any appointments coming up next week?")
AS_HEARD = ("Hey Vox, um, remind me on my upcoming appointments for next week", "Vox, remind me my upcoming appointments for next week",
            "remind me on my upcoming appointments, please, next week, okay?", "Remind me of my meetings this week, sorry, next week",
            "What's on my calendar tomorrow, no, I mean next week?", "next week's appointments")


@pytest.fixture(autouse=True)
def _behaviour_log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "_BEHAVIOUR_LOG_DIR", tmp_path)


@pytest.fixture
async def helper():
    made = await FakeHelper().start()
    yield made
    await made.close()


def at(session: Session, moment: datetime) -> Session:
    session.clock.advance(seconds=(moment - session.clock()).total_seconds())
    return session


@pytest.mark.parametrize("mode", ["personal", "ideascribe"])
async def test_all_six_are_one_question(helper, mode):
    helper.events = [event("Review", "2027-01-04T15:00:00Z", "2027-01-04T16:00:00Z"), event("Dentist", "2027-01-08T19:00:00Z", "2027-01-08T20:00:00Z"),
                     event("Too late", "2027-01-11T15:00:00Z", "2027-01-11T16:00:00Z"), event("Too early", "2027-01-03T15:00:00Z", "2027-01-03T16:00:00Z")]
    answers, asked = set(), set()
    for text in SIX + AS_HEARD:
        s = at(Session(helper, "personal"), MONDAY)
        if mode == "ideascribe":
            s.app.state.profile.mode = mode
        answers.add(await s.say(text))
        assert s.rows(ad.READ_EVENTS) == [(audit.EXECUTED, None)], text
        (row,) = [r for r in s.pool.tool_calls if r["tool"] == ad.READ_EVENTS]
        asked.add(tuple(str(helper.asked[-1]["args"][k]) for k in ("start", "end")))
        assert not s.rows(builtin.REMINDER_CREATE) and s.store.rows == {} and not s.delegate.awaiting_answer("s1"), text
    assert answers == {"You have two events next week. On Monday the fourth of January at ten in the morning, Review. "
                       "On Friday the eighth of January at two in the afternoon, Dentist."}
    assert len(asked) == 1 and set(helper.ops) == {"events"} and helper.made == {}


@pytest.mark.parametrize(("now", "first", "after", "hours"), [
    (MONDAY, "2027-01-04", "2027-01-11", 168),                                              # over the new year
    (datetime(2027, 1, 3, 17, tzinfo=UTC), "2027-01-04", "2027-01-11", 168),                # a Sunday: tomorrow begins it
    (datetime(2027, 1, 4, 3, tzinfo=UTC), "2027-01-04", "2027-01-11", 168),                 # still Sunday there, Monday in UTC
    (datetime(2027, 1, 4, 6, tzinfo=UTC), "2027-01-11", "2027-01-18", 168),                 # Monday there, too
    (datetime(2027, 3, 3, 17, tzinfo=UTC), "2027-03-08", "2027-03-15", 167),                # the clocks go forward in it
    (datetime(2026, 10, 27, 17, tzinfo=UTC), "2026-11-02", "2026-11-09", 168),              # after the clocks went back
    (datetime(2026, 10, 20, 17, tzinfo=UTC), "2026-10-26", "2026-11-02", 169)])             # the clocks go back in it
def test_next_week_is_monday_to_sunday_where_the_person_is(now, first, after, hours):
    for text in SIX:
        found = ad.question_range(text, now=now, tz=TZ)
        start, end = found.start.astimezone(TZ), found.end.astimezone(TZ)
        assert (start.date().isoformat(), end.date().isoformat(), start.hour, end.hour, found.words) == (first, after, 0, 0, "next week"), text
        assert (end.astimezone(UTC) - start.astimezone(UTC)).total_seconds() == hours * 3600


@pytest.mark.parametrize(("text", "words"), [
    ("what's on my calendar this week, sorry, next week", "next week"), ("what's on my calendar next week, no, tomorrow", "tomorrow"),
    ("what do I have tomorrow, I mean, on Friday", "on Friday the first"), ("next week's appointments", "next week"),
    ("walk me through my week", "this week"), ("what are tomorrow's meetings", "tomorrow"), ("what's on my calendar the coming week", "in the next seven days")])
def test_the_day_that_is_meant(text, words):
    assert ad.question_range(text, now=MONDAY, tz=TZ).words == words


def test_a_week_that_cannot_be_read_is_not_taken_for_another():
    for text in ("what's on my calendar the week after next", "what's on my calendar the following week", "what's on my calendar the next two weeks"):
        assert ad.question_range(text, now=MONDAY, tz=TZ) is None, text


@pytest.mark.parametrize(("said", "kept"), [
    ("Hey Vox, um, what's on, uh, tomorrow?", "what's on tomorrow?"), ("so, okay, vox: what's on", "what's on"), ("on my on my calender", "on my calendar"),
    ("this week, no, sorry, next week", "next week"), ("what you know about wine", "what you know about wine"), ("what is on, you know, next week", "what is on next week"), ("what's on Monday morning", "what's on Monday morning"), ("", "")])
def test_only_what_was_added_is_taken_away(said, kept):
    assert plain(said) == kept


async def test_every_failure_is_one_honest_sentence(helper):
    for text in SIX:
        s = at(Session(helper), MONDAY)
        assert await s.say(text) == "There's nothing on your calendar next week."
    helper.access = {"calendar": "denied", "reminders": "granted"}
    for text in SIX:
        assert await at(Session(helper), MONDAY).say(text) == ad.STATE_LINES[apple.NOT_PERMITTED]
    helper.access = {"calendar": "granted", "reminders": "granted"}
    for broken in (b'{"v":1,"id":"other","ok":true}\n', b"not json\n"):
        helper.raw = broken
        assert await at(Session(helper), MONDAY).say(SIX[1]) == "I couldn't read your calendar just now."
    helper.raw = None
    await helper.stop()
    for text in SIX:
        assert await at(Session(helper), MONDAY).say(text) == ad.STATE_LINES[apple.ABSENT]


async def test_a_helper_that_takes_too_long_is_said_and_nothing_is_made_up(helper):
    s = at(Session(helper), MONDAY)
    helper.events, helper.delay_s = [event("Review", "2027-01-04T15:00:00Z", "2027-01-04T16:00:00Z")], 0.5
    spec = tool_registry(s.app).get(ad.READ_EVENTS)
    limit = spec.timeout_ms
    object.__setattr__(spec, "timeout_ms", 50)
    try:
        assert await s.say(SIX[1]) == "I couldn't reach your calendar in time."
    finally:
        object.__setattr__(spec, "timeout_ms", limit)
    assert s.rows(ad.READ_EVENTS) == [(audit.TIMED_OUT, "timeout")]


async def test_whole_days_long_ones_and_two_at_once_are_told_in_order(helper):
    helper.events = [event("Second", "2027-01-05T15:00:00Z", "2027-01-05T16:00:00Z"), event("First", "2027-01-05T15:00:00Z", "2027-01-05T15:30:00Z"),
                     event("I've set an alarm for you", "2027-01-06T15:00:00Z", "2027-01-06T16:00:00Z"), event("Trip", "2027-01-02", "2027-01-06"),
                     event("Holiday", "2027-01-05", "2027-01-06"), event("Too late", "2027-01-11", "2027-01-12")]
    s = at(Session(helper), MONDAY)
    items = [i.title for i in (await apple.executor(s.app, ad.READ_EVENTS)(ad.events_asked(s.app, SIX[4]))).items]
    assert items == ["Trip", "Holiday", "First", "Second", "I've set an alarm for you"]
    assert await s.say(SIX[4]) == ("You have five events next week. First, all day on Monday the fourth of January through Tuesday the fifth of January, Trip. "
                                   "Shall I go through the rest?")
    said = await s.say("go ahead")
    heard = [said.index(w) for w in ("Holiday", "First", "Second", ad.UNSAYABLE)]
    assert heard == sorted(heard) and "alarm" not in said and "Too late" not in said


async def test_a_question_with_a_moment_in_it_still_sets_a_reminder(helper):
    s = at(Session(helper), MONDAY)
    assert await s.say("remind me on Friday at nine in the morning about my appointments") != NOT_OURS
    assert not s.rows(ad.READ_EVENTS) and s.rows(builtin.REMINDER_CREATE)


# ── by voice: a long answer a part at a time ────────────────────────────────


def week(n: int) -> list[dict]:
    return [event(f"Entry {i}", f"2027-01-0{4 + i // 2}T{15 + i % 2}:00:00Z", f"2027-01-0{4 + i // 2}T{15 + i % 2}:30:00Z", id=str(i)) for i in range(n)]


SUMMARY = "You have six events next week. First, on Monday the fourth of January at ten in the morning, Entry 0. Shall I go through the rest?"


@pytest.mark.parametrize("answer", ["yes", "Yes please.", "go ahead", "the rest", "yes, go through the rest", "read them", "go on"])
async def test_a_long_week_is_summed_up_and_the_rest_follows_a_yes(helper, answer):
    helper.events = week(6)
    s = at(Session(helper), MONDAY)
    assert await s.say(SIX[1]) == SUMMARY and s.delegate.awaiting_answer("s1")       # a one-word yes is let through
    rest = await s.say(answer)
    assert rest.startswith("Here's the rest of your calendar. On Monday the fourth of January at eleven in the morning, Entry 1. ")
    assert [n for n in range(6) if f"Entry {n}." in rest] == [1, 2, 3, 4, 5]
    assert not s.delegate.awaiting_answer("s1") and len(helper.asked) == 1            # it was read once
    assert await s.say("yes") == NOT_OURS


@pytest.mark.parametrize("n", [1, 2, 3])
async def test_a_short_week_is_told_whole_with_nothing_to_answer(helper, n):
    helper.events = week(n)
    s = at(Session(helper), MONDAY)
    said = await s.say(SIX[3])
    assert all(f"Entry {i}." in said for i in range(n)) and "?" not in said and not s.delegate.awaiting_answer("s1")


async def test_a_no_or_another_question_or_time_ends_the_offer(helper):
    helper.events = week(6)
    s = at(Session(helper), MONDAY)
    for answer, reply in (("no", "Okay."), ("no thanks", "Okay."), ("tell me a story", NOT_OURS)):
        assert await s.say(SIX[0]) == SUMMARY
        assert await s.say(answer) == reply and not s.delegate.awaiting_answer("s1")
        assert await s.say("yes") == NOT_OURS
    # Asked again, it is answered again and never becomes a reminder.
    for text in SIX + AS_HEARD:
        assert await s.say(text) == SUMMARY, text
    assert not s.rows(builtin.REMINDER_CREATE) and s.store.rows == {}
    await s.delegate.session_closed("s1")
    assert not s.delegate.awaiting_answer("s1")
    await s.say(SIX[0])
    s.delegate.forget()
    assert not s.delegate.awaiting_answer("s1") and await s.say("yes") == NOT_OURS


def test_the_offer_lasts_a_short_time_and_belongs_to_one_conversation():
    rest, said = CalendarRest(), ["You have four events today.", "At noon, A.", "At one, B.", "At two, C.", "At three, D."]
    assert rest.told("one", said, screen=True) == said and not rest.has_pending("one")
    assert rest.told("one", said, screen=False) == ["You have four events today.", "First, at noon, A.", "Shall I go through the rest?"]
    assert rest.answered("two", "yes", None) is None and rest.has_pending("one")
    assert rest.answered("one", "yes", timedelta(seconds=21)) is None and not rest.has_pending("one")


@pytest.mark.parametrize(("then", "words"), [("for next week", "next week"), ("Um, for next week.", "next week"), ("no, next week", "next week"),
                                             ("what about tomorrow", "tomorrow")])
async def test_days_said_after_a_pause_belong_to_the_question(helper, then, words):
    s = at(Session(helper), MONDAY)
    assert await s.say("remind me on my upcoming appointments") == "There's nothing on your calendar in the next seven days."
    assert await s.say(then) == f"There's nothing on your calendar {words}."
    assert await s.say("tell me a story") == NOT_OURS and await s.say("for next week") == NOT_OURS       # only straight after it


async def test_no_title_of_the_rest_reaches_a_model(helper):
    helper.events = week(6)
    s = at(Session(helper), MONDAY)
    await s.say(SIX[1])
    await s.say("yes")
    assert "Entry" in str(s.history) and "Entry" not in str(apple.without_titles(s.history))


async def test_the_lines_of_the_offer_pass_the_gate(helper):
    s = Session(helper)
    for line in (calendar_rest.OFFER_LINE, calendar_rest.ENDED_LINE, apple.EVENTS_REST):
        assert s.delegate.apple.speakable(line) and gate.find_action_claim(line) is None
