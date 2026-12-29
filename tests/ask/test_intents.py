"""Which question needs what (VOX-ANS-003). A source that is not there is named, and nothing else is read in its place."""
import pytest

from app.local.ask.answer import intents


@pytest.mark.parametrize(("said", "away"), [
    ("Anything urgent in my inbox?", ["email"]), ("Do I have any unread emails?", ["email"]), ("Did Mara email me?", ["email"]), ("What's my bank balance?", ["your bank"]), ("How's my sleep this month?", ["your health data"]),
    ("How well did I sleep last night?", ["your health data"]), ("Did I keep my morning routine this week?", ["your daily habits"]), ("How are my job applications going?", ["your job applications"]),
    ("What is in my Things inbox?", []), ("What did the email in the recording say?", []), ("How do bees sleep in winter?", []), ("Which book explains email protocols?", []), ("What is on my calendar tomorrow?", []), ("How do I balance a hive?", []),
    ("How many steps does the recipe have?", [])])
def test_an_area_without_a_source_is_known_by_its_words(said, away):
    assert intents.away(said) == away


def test_a_mail_connector_speaks_for_itself():
    assert intents.away("Anything urgent in my inbox?", ["gmail"]) == []


def test_a_question_that_asks_for_more_is_answered_as_far_as_it_can_be():
    assert intents.only_that("Anything urgent in my inbox?") and not intents.only_that("What is on my calendar and in my mail?")


def test_each_intent_has_its_blocks():
    assert intents.fits("free_time", [{"type": "summary"}, {"type": "free_slots"}, {"type": "agenda"}])
    assert not intents.fits("free_time", [{"type": "summary"}, {"type": "agenda"}]) and not intents.fits("missing_access", [{"type": "abstain"}, {"type": "list"}])
