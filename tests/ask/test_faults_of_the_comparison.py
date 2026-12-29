"""The faults that the comparison of 2026-12-29 found (docs/plans/visual-answers-result), each with other words than those it was found with. Invented calendars."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.local.ask import claims, nodes, rules
from app.local.ask.answer import intents
from app.local.ask.tools import read_calendar

TZ = ZoneInfo("America/Toronto")
NOW = datetime(2026, 12, 29, 10, tzinfo=TZ)          # a Tuesday


@pytest.mark.parametrize(("said", "day"), [
    ("Do I have meetings and reminders today?", "today"), ("What reminders and appointments do I have tomorrow?", "tomorrow"), ("What is due today and which events do I have?", "today"),
    ("What reminders do I have tomorrow?", None), ("Do I have reminders and events this week?", None), ("What did we decide about meetings and tasks today?", None)])
def test_two_lists_of_one_day_are_that_day(said, day):
    assert rules.day(said) == day


@pytest.mark.parametrize(("said", "asks"), [
    ("Could I squeeze in a walk at 3 pm tomorrow?", True), ("Am I free at 11 on Friday?", True), ("Do I have time for a call at noon today?", True), ("Is 4 pm free tomorrow?", True), ("Can I meet Mira at 10:30 tomorrow?", True),
    ("When am I free tomorrow?", False), ("Could I fit in a lunch tomorrow?", False), ("How do pilots fit in a rest at noon?", False), ("Do I have time to read this book?", False)])
def test_a_question_on_one_time_is_told_from_one_on_the_day(said, asks):
    assert rules.one_time(said) is asks


@pytest.mark.parametrize(("said", "answer"), [
    ("Could I squeeze in a walk at 3 pm tomorrow?", "Yes, 15:00 to 16:00 tomorrow is free. \"Mira's birthday\" stands on that day, all day [1]."), ("Am I free at 11 tomorrow?", "No, 11:00 to 12:00 tomorrow is not free: \"Tax papers\" is from 11:30 to 12:30 [1]."),
    ("Do I have time at 10:30 tomorrow for 30 minutes?", "Yes, 10:30 to 11:00 tomorrow is free."), ("Is noon tomorrow taken?", "No, 12:00 to 13:00 tomorrow is not free: \"Tax papers\"")])
def test_code_says_whether_a_time_is_free(said, answer):
    look = type("L", (), {"question": said, "now": NOW})()
    begins, ends = read_calendar._asked_time(look)
    items = [{"title": "Tax papers", "start": "2026-12-30T11:30:00-05:00", "end": "2026-12-30T12:30:00-05:00", "allDay": False}, {"title": "Mira's birthday", "start": "2026-12-30", "end": "2026-12-31", "allDay": True}]
    made = read_calendar._is_free({"items": items, "ref": {"words": "tomorrow"}}, begins, ends)
    assert made["answer"].startswith(answer) and made["ref"]["asked"]


@pytest.mark.parametrize(("said", "before", "meant"), [
    ("What is on my calendar the day after?", "What do I have tomorrow?", "What is on my calendar on Thursday?"), ("And when am I free on that day?", "What is on my calendar on Friday?", "And when am I free on Friday?"),
    ("What about the next day?", "What do I have today?", "What about tomorrow?"), ("What is on my calendar the day after?", "Which rivers are long?", "What is on my calendar the day after?"),
    ("What is planned the day after tomorrow?", "What do I have tomorrow?", "What is planned the day after tomorrow?"), ("What did he say on that day?", "", "What did he say on that day?")])
def test_that_day_is_the_day_of_the_question_before(said, before, meant):
    assert rules.meant(said, before, NOW) == meant


@pytest.mark.parametrize(("said", "mail"), [("Did Theo reply?", True), ("Have the landlords got back to me?", True), ("Has anybody e-mailed about the flat?", True), ("Did Theo answer the question in the meeting?", False), ("Have I written the letter?", False)])
def test_who_wrote_back_is_a_question_for_mail(said, mail):
    assert ("email" in intents.away(said)) is mail


@pytest.mark.parametrize(("said", "changes"), [("Push my dentist back a week", True), ("Bring my review forward to Monday", True), ("Delay my flight by a day", True), ("Put off my call", True), ("What pushed my grades back?", False), ("Bring my notes together on bees", False)])
def test_a_wish_to_move_something_is_told_in_other_words_too(said, changes):
    assert (nodes._CHANGE.search(said) is not None) is changes


@pytest.mark.parametrize("reply", ["Bees sleep [1].\nNOT_FOUND: 2", "Bees sleep [1]. (NOT_FOUND: 1, 2)", "Bees sleep [1].\n\n**NOT_FOUND**: 2.", "Bees sleep [1]. NOT_FOUND"])
def test_our_own_mark_never_reaches_a_person(reply):
    assert claims.no_marker(reply, a_subject=False) == "Bees sleep [1]."


@pytest.mark.parametrize(("said", "words"), [("Which day is the harvest festival?", ["harvest", "festival"]), ("When is my dentist appointment?", ["dentist"]), ("When is the industrial revolution?", None)])
def test_an_entry_is_looked_for_by_its_name(said, words):
    assert rules.find(said) == words
