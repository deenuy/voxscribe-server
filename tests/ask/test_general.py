"""What is generally known, for a question that nothing the person keeps answers. Invented questions."""
from __future__ import annotations

import pytest

from app.local.agents.models import ModelFailed
from app.local.ask import general
from tests.ask.conftest import Script, asked, call, plan

COACH = "What is the role of a career coach after 20 years of experience?"


@pytest.mark.parametrize("question", [COACH, "What is the role of career coach after 20 years of industry experience?", "How do I write a good opening line for a speech?", "Why do bees leave a hive in spring?", "Explain the difference between a goal and a habit",
                                      "Vox, what makes a good listener?", "Tips for a first day in a new job"])
def test_a_general_question_may_be_answered(question):
    assert general.fits(question)


@pytest.mark.parametrize("question", [
    "What is my dentist's number?", "What did I promise Mira?", "What is on my calendar?", "What is the price of honey?", "Who is the mayor of Springfield?", "What is the latest news on bees?", "What should I do about chest pain?",
    "What are the tax rules for a hive?", "How do I invest 1,000 dollars?", "What is the revenue of Acme Honey?", "How many people live in Oslo?", "What does the contract say?", "What do the notes say about the kitchen?", "What is it?", "Hello there Vox",
    "What is the best phone to buy?", "Show my reminders", "What are you?"])
def test_what_needs_a_source_never_is(question):
    assert not general.fits(question)


async def test_it_takes_the_place_of_not_found_and_says_where_it_comes_from(running):
    models = Script(plan(call("search_passages", "career coach")), writes=["A coach is a sounding board for bigger moves."])
    result, events = await asked(running[0], COACH, models)
    assert result["answer"] == "A coach is a sounding board for bigger moves."
    assert result["checks"]["answered"] and result["sources"] == [] and result["blocks"] == [] and result["card"] is None
    assert [n["code"] for n in result["notices"]] == ["general_knowledge"]
    assert events[-1]["type"] == "done" and events[-1]["answer"] == result["answer"]


async def test_what_needs_a_source_ends_as_before_and_so_does_a_model_that_fails(running):
    models = Script(plan(call("search_passages", "mira")), writes=["She is a dentist."])
    result, _ = await asked(running[0], "Who is Mira Holt?", models)
    assert not result["checks"]["answered"] and models.writes == ["She is a dentist."]
    result, _ = await asked(running[0], COACH, Script(plan(call("search_passages", "career coach")), writes=[["A coach ", ModelFailed("timed_out")]]))
    assert not result["checks"]["answered"] and "A coach" not in result["answer"]
    result, _ = await asked(running[0], COACH, Script(plan(call("search_passages", "career coach")), writes=["NOT_FOUND"]))
    assert not result["checks"]["answered"]


async def test_the_time_is_told_without_a_model(running):
    models = Script()
    result, _ = await asked(running[0], "What time is it in Tokyo?", models)
    assert result["answer"].startswith("In Tokyo it is ") and models.sees == [] and result["checks"]["byCode"]


@pytest.mark.parametrize(("question", "wanted"), [
    ("Give me 5 todos to do some pre-work", True), ("Suggest three questions for an interview", True), ("Can you give me some ideas for a birthday party?", True), ("Give me five more steps to prepare the talk", True),
    ("Give me my 5 todos", False), ("Give me 5 todos from my list", False), ("Give me 3 tasks due today", False), ("Give me some tips to invest money", False), ("Give me the to-dos for Friday", False), ("What are my to-dos?", False)])
def test_suggestions_are_told_from_the_persons_own_list(question, wanted):
    assert general.suggests(question) is wanted


async def test_suggestions_come_from_the_conversation_and_not_from_the_list(running):
    first, _ = await asked(running[0], COACH, Script(plan(call("search_passages", "career coach")), writes=["A coach is a sounding board."]))
    models = Script(writes=["1. Write down three goals."])
    result, _ = await asked(running[0], "Give me 5 todos to do some pre-work", models, thread=first["threadId"])
    assert result["answer"] == "1. Write down three goals." and [n["code"] for n in result["notices"]] == ["general_knowledge"]
    assert "sounding board" in models.saw("general")[0] and len(models.sees) == 1
