"""Which questions are the person's own week (VOX-ANS-008), and when a follow-up may go on. Invented words only.

A question is the person's week only when the sentence is about their own week, schedule, calendar, agenda,
plans or diary, or about "I" being busy or free in a week. A week word found elsewhere is not enough.
"""

from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.local.week import ranges, route

TZ = ZoneInfo("America/Toronto")
NOW = datetime(2026, 12, 30, 11, 0, tzinfo=TZ)

MINE = [
    "How does my upcoming week schedule looks like?",
    "How is my upcoming week schedule looks like?",
    "What's next week looking like?",
    "Be honest, is my week too packed?",
    "How is my week looking?",
    "What's on my calendar for the next seven days?",
    "Am I busy next week?",
    "Do I have anything on this week?",
    "What's my week looking like?",
    "Is my schedule full next week?",
    "How busy am I this week?",
    "When am I free this week?",
    "Anything on my calendar for next week?",
    "What do I have this week?",
    "Give me an overview of my week",
    "How's my schedule looking for next week?",
    "Are we booked up next week?",
    "Is my week too busy?",
    "What's on my agenda this week?",
    "Do I have any plans this week?",
]

NOT_MINE = [
    "What's the weather like this week?",
    "How does the weather look next week?",
    "What movies look good this week?",
    "What is new in AI this week, anything like last week?",
    "How is the stock market looking this week?",
    "Is the library full next week?",
    "find me jobs like this one from this week",
    "How busy is the airport this week?",
    "Is there a free concert next week?",
    "How's my mom doing this week?",
    "Give me an overview of the news this week",
    "What does the full moon look like next week?",
    "Is there any free time on the parking meter?",
    "How is my dog's schedule next week?",
    "What's my neighbour's week like?",
    "Cancel that reminder",
    "Set a timer for ten minutes",
    "Remind me Friday",
    "You're pretty smart for a blue bear",
    "It's been a long day",
    "today",
]


@contextmanager
def conversation(key: str):
    token = route.ASK.set(key)
    try:
        yield
    finally:
        route.ASK.reset(token)


def test_the_persons_own_week_is_taken():
    for sentence in MINE:
        assert route.reading(route._words(sentence)) is not None, sentence


def test_other_subjects_are_not_taken():
    for sentence in NOT_MINE:
        assert route.reading(route._words(sentence)) is None, sentence


def test_follow_up_move_or_cancel_needs_a_named_event_or_that_going_to_a_day():
    assert route.follow(route._words("Move that to Friday"))[0] == route.MODE_CHANGE
    assert route.follow(route._words("Cancel the dentist appointment"))[0] == route.MODE_CHANGE
    for sentence in ["Cancel that reminder", "delete it", "remove it from my shopping list",
                     "change that to 5 minutes", "push that timer by ten minutes", "Cancel that"]:
        assert route.follow(route._words(sentence)) is None, sentence


def test_follow_up_days_and_the_week_after_and_free_time():
    assert route.follow(route._words("What about Thursday?")) == (route.MODE_DAY, "thursday")
    assert route.follow(route._words("and Thursday")) == (route.MODE_DAY, "thursday")
    assert route.follow(route._words("on Friday")) == (route.MODE_DAY, "friday")
    assert route.follow(route._words("Thursday?")) is None
    assert route.follow(route._words("today")) is None
    assert route.follow(route._words("and the week after?"))[0] == route.MODE_AFTER
    assert route.follow(route._words("When am I free?"))[0] == route.MODE_FREE
    assert route.follow(route._words("Is there any free time on the parking meter?")) is None


def test_the_memory_is_per_conversation_and_five_minutes():
    app = SimpleNamespace(state=SimpleNamespace())
    span = ranges.named(NOW, TZ)[ranges.NEXT_7]
    with conversation("ask:one"):
        route._remember(app, span)
        assert route._memory(app) is not None
    with conversation("ask:two"):
        assert route._memory(app) is None, "another conversation does not go on from it"
    with conversation("ask:one"):
        held = route._held(app)[(None, "ask:one")]
        held["at"] -= route.MEMORY_S + 1
        assert route._memory(app) is None, "after five minutes it is not held"
        route._remember(app, span)
        route.forget(app)
        assert route._memory(app) is None, "another question clears it"


def test_no_conversation_means_no_memory():
    app = SimpleNamespace(state=SimpleNamespace())
    span = ranges.named(NOW, TZ)[ranges.NEXT_7]
    route._remember(app, span)
    assert route._memory(app) is None

