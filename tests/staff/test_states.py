"""Which change of a piece of work is allowed, and which words ask about the staff. Pure."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.local.staff import say
from app.local.staff import states as st

NOW = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)


@pytest.mark.parametrize("kind", st.TYPES)
@pytest.mark.parametrize("closed", st.CLOSED)
def test_what_is_closed_stays_closed(kind, closed):
    for to in st.STATES:
        if to == closed:
            assert st.check(kind, closed, to) is False
        else:
            with pytest.raises(st.NotAllowed) as refused:
                st.check(kind, closed, to)
            assert refused.value.code == "closed"


@pytest.mark.parametrize(("kind", "may"), [
    (st.ALWAYS_ON, set()), (st.STANDING, {st.CANCELLED, st.EXPIRED}), (st.SCHEDULED, {st.CANCELLED, st.EXPIRED}), (st.SYSTEM, {st.CANCELLED}),
    (st.WATCH, {st.COMPLETED, st.EXPIRED, st.CANCELLED}), (st.MISSION, set(st.CLOSED)), (st.ONE_OFF, set(st.CLOSED))])
def test_how_each_kind_may_end(kind, may):
    """A time that failed never closes what comes back, and the chief's post never closes."""
    for before in st.OPEN:
        for to in st.CLOSED:
            if to in may:
                assert st.check(kind, before, to) is True
            else:
                with pytest.raises(st.NotAllowed):
                    st.check(kind, before, to)


def test_a_wait_a_run_and_back():
    way = (st.SLEEPING, st.WORKING, st.RETRYING, st.WORKING, st.SLEEPING, st.PAUSED, st.SLEEPING)
    assert all(st.check(st.SCHEDULED, a, b) for a, b in zip(way, way[1:], strict=False))
    assert st.check(st.SCHEDULED, st.PAUSED, st.PAUSED) is False            # asked twice, done once
    for before, to, code in ((st.PAUSED, st.WORKING, "not_from_here"), (st.SLEEPING, st.RETRYING, "not_from_here")):
        with pytest.raises(st.NotAllowed) as refused:
            st.check(st.SCHEDULED, before, to)
        assert refused.value.code == code
    with pytest.raises(st.NotAllowed) as refused:
        st.check(st.ALWAYS_ON, st.WATCHING, st.PAUSED)
    assert refused.value.code == "always_on"


@pytest.mark.parametrize("kind", st.MUST_END)
def test_a_watch_and_a_mission_have_an_end(kind):
    with pytest.raises(ValueError):
        st.Assignment("x", "1", kind, "Bees", st.WATCHING)
    assert st.Assignment("x", "1", kind, "Bees", st.WATCHING, expires_at=NOW + timedelta(days=1)).open


@pytest.mark.parametrize("words", [
    "What is my team working on?", "Hey Vox, what's my team working on right now?", "what are my agents doing", "What is my staff up to?", "Who is working on what?",
    "Are my agents busy?", "how are my agents getting on", "What is everyone on my team working on?", "Give me the status of my staff"])
def test_words_that_ask_about_the_staff(words):
    assert say.asked(words)


@pytest.mark.parametrize("words", [
    "How is my team doing?", "What is my team working on for the Harbour proposal?", "What are you working on?", "Write to my team about the kitchen", "What is my team?",
    "Who works at Example Robotics?", "What did my agents say about the hives?", "what is my team's next match", "Tell my staff that I am late"])
def test_words_that_ask_something_else(words):
    assert not say.asked(words)
