"""The time and the day by rule: here, in a city, and nothing for what is another question."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.local.ask import clock

NOW = datetime(2026, 12, 29, 13, 5, tzinfo=ZoneInfo("America/Toronto"))


@pytest.mark.parametrize("asked, said", [
    ("What time is it in Tokyo?", "In Tokyo it is 3:05 on Wednesday, which is tomorrow for you."),
    ("what's the time in new delhi right now", "In New Delhi it is 23:35."),
    ("What time is it?", "It is 13:05."),
    ("vox, what time is it now?", "It is 13:05."),
    ("What is the date today?", "It is Tuesday, December 29, 2026."),
    ("What day is it in Sydney?", "In Sydney it is Wednesday, December 30, 2026."),
    ("What’s the time in the UK", "In UK it is 18:05."),
])
def test_it_is_told_at_once(asked, said):
    assert clock.told(asked, NOW) == said


@pytest.mark.parametrize("asked", ["What time is my meeting in Tokyo?", "What time is it in Atlantis?", "What is on my calendar today?", "time", "date", "What day is the concert?", "How much time is it to Tokyo?",
                                   "What time is it in Tokyo when I land?", "day planner"])
def test_other_questions_go_on(asked):
    assert clock.told(asked, NOW) is None
