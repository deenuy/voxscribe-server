"""What of a message may reach the web by itself (VOX-GOL-010, privacy rule 11): only a question that needs a source, and never what somebody says about themselves.
Invented lines. Rules alone: no engine, no model, no database, no search."""
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.local.ask import aims, helper, outward, seeks, web_steps
from app.local.ask.tools.base import Look


@pytest.mark.parametrize("text", [
    "Hi, anybody there? I baked a pie and I can't settle.", "When is a garden finished? I planted two and I still dislike them.", "Hello there, how are you?", "How can I stop feeling lonely?", "My sister is pregnant, what can she eat?",
    "We had a bad day. Is that normal?", "I love him, does he love me?", "Good evening! What a week.", "I painted the whole fence today.", "Who apologises after a quarrel, the louder one or the calmer one?",
    "Why do people keep diaries when there is Google?", "Does a long walk need a goal, or only shoes?", "Would a painter without colours be a better painter or a worse one?", "What should I cook first, something quick?",
    "Is silence a form of respect or of boredom?", "Must a neighbour be polite, or only quiet?", "What is love?", "What does it cost?", "Who directed it?", "I am searching for the right colour", "Could you check whether I am ill?", "We are looking for happiness online and find nothing",
])
def test_a_remark_a_feeling_and_a_view_never_go_out(text):
    assert outward.question_in(text) == "" and outward.words_for(text) == ""


@pytest.mark.parametrize(("text", "goes"), [
    ("My knee hurts. When does the pharmacy open?", "When does the pharmacy open?"), ("Oh, the poor keeper. Who inherits the lighthouse, Ada or Bram?", "Who inherits the lighthouse, Ada or Bram?"), ("How do I descale a kettle?", "How do I descale a kettle?"),
    ("My head hurts from meetings. What's the capital of Mongolia?", "What's the capital of Mongolia?"), ("Which laptop is best for editing video?", "Which laptop is best for editing video?"), ("Who directed the ferry film?", "Who directed the ferry film?"),
    ("What is identity resolution?", "What is identity resolution?"), ("What's the latest news on the strike?", "What's the latest news on the strike?"), ("Why is the sky blue?", "Why is the sky blue?"), ("What time does the ferry leave on Sunday?", "What time does the ferry leave on Sunday?"), ("Will it rain in Porto tomorrow?", "Will it rain in Porto tomorrow?"), ("I would like to know how far away the moon is", "how far away the moon is"), ("How do beekeepers calm their bees?", "How do beekeepers calm their bees?"), ("Which countries use the guilder?", "Which countries use the guilder?"), ("Explain how a heat pump works.", "Explain how a heat pump works."),
])
def test_a_question_that_needs_a_source_goes_out_alone(text, goes):
    assert outward.question_in(text) == goes


@pytest.mark.parametrize(("text", "goes"), [
    ("Look up the opening hours of the museum because I am sad and want to go out", "Look up the opening hours of the museum"), ("I had an awful day. Can you look up flights to Lisbon in May?", "Can you look up flights to Lisbon in May?"),
    ("Find me a good dal recipe, I am so tired", "Find me a good dal recipe"), ("Build me a list of ferry companies in Portugal", "Build me a list of ferry companies in Portugal"), ("Compare the cost of two ferries to Porto", "Compare the cost of two ferries to Porto"),
])
def test_a_search_that_is_asked_for_is_a_yes_and_goes_without_the_reason(text, goes):
    assert outward.words_for(text) == goes


def test_every_way_to_the_web_is_held_to_it():
    talk = helper.Talk(begun=True)
    for way in (helper.Way(aims.RESEARCH, "On it."), helper.held_to(type("A", (), {"places": ("web_search",)})(), helper.Way(aims.LOOKUP))[0]):
        assert helper.for_the_web(way, talk, "My knee hurts and I feel old").intent == aims.TALK
        assert helper.for_the_web(way, talk, "My knee hurts. When does the pharmacy open?").request == "When does the pharmacy open?"
    assert helper.for_the_web(helper.Way(aims.RESEARCH, "On it."), talk, "Compare my rent with the rents in Porto").intent == aims.LOOKUP       # what they keep comes first, and the card asks before any of it goes out
    # A yes to "look it up" is for the question before it, and even then not for what they said about themselves beside it.
    assert helper.for_the_web(helper.Way(aims.RESEARCH, request="I feel awful. Is the moon closer today?"), talk, "yes, look it up").request == "Is the moon closer today?"
    # "And in Porto?" goes on with an answer from the web.
    assert helper.for_the_web(helper.Way(aims.RESEARCH), helper.Talk(last_intent=aims.RESEARCH), "And in Porto?").request and helper.for_the_web(helper.Way(aims.RESEARCH), helper.Talk(last_intent=aims.RESEARCH), "And I feel better?").intent == aims.TALK


def test_the_planner_of_the_search_is_not_given_earlier_remarks():
    look = Look(None, "", "t", datetime.now(UTC))
    made = helper.looks_for(helper.Way(aims.RESEARCH, request="And in Porto?"), look, helper.Talk(before=["I feel old, when does that stop?", "Is there a ferry to Lisbon?"]), "And in Porto?")
    assert made.before == ["Is there a ferry to Lisbon?"] and made.question == "And in Porto?"


@pytest.mark.parametrize(("text", "talked"), [
    ("Hi, anybody there? I baked a pie and I can't settle.", True), ("Does a long walk need a goal, or only shoes?", True), ("A tent or a cabin, where would we be happier?", True), ("Recommend one cheerful song for the kitchen.", True), ("What is love?", True),
    ("How many friends does a person need?", True), ("What makes a finale good?", True), ("Why do people keep diaries when there is Google?", True),
    ("Who rang the bell?", False), ("When is the rent due?", False), ("What did the keeper do?", False), ("We picked the blue one, what does it cost?", False), ("How do I descale a kettle?", False), ("Which laptop is best for editing video?", False),
])
def test_a_view_is_answered_in_conversation_and_any_other_question_is_looked_for_in_what_they_keep(text, talked):
    assert outward.view(text) is talked


def test_what_was_agreed_in_this_conversation_is_found_in_it():
    turns = [("Here is a rule: no reminders after supper.", "I vote for that."), ("And the walk goes along the river.", "Deal.")]
    assert seeks.of_this_chat("What did we decide about the reminders after supper?", turns) and seeks.of_this_chat("What did we agree about the walk, was it the river?", turns)
    # Another day, a place that keeps things, or a thing that never came up here: that is looked for.
    for text in ("What did we decide about the reminders last week?", "What did we decide about the reminders after supper in the recording?", "What did we decide about the logo?", "What did we decide about the reminders of the roofer?"):
        assert not seeks.of_this_chat(text, turns), text


def _way(text, **talk):
    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(providers="ollama", profile="personal", one_vox=True)))
    talk = helper.Talk(**{"begun": True, "topic": True, "last_intent": aims.TALK, "last": "Is luck real?", "turns": [("Is luck real?", "I lean yes."), ("I watched a good film last night.", "Which one?")]} | talk)
    return helper.for_the_web(helper.decide(app, text, None, talk, names_own=False, narrowed=(), inside=False), talk, text)


def test_in_a_conversation_a_view_is_talked_over_and_a_fact_is_looked_up(monkeypatch):
    monkeypatch.setattr(helper, "product_mode", lambda app: "personal")
    monkeypatch.setattr(helper.assembled, "on", lambda app: True)
    for text in ("New topic. Can a family choir stay in tune?", "Who apologises after a quarrel, the louder one or the calmer one?", "Pines or palms, where would we live longer?", "Recommend one cheerful song for the kitchen.", "Who is to blame when the ferry is late?"):
        assert _way(text).intent == aims.TALK, text
    for text in ("Oh, the poor keeper. Who inherits the lighthouse, Ada or Bram?", "In The Quiet Harbour, what does Ada Bram teach?", "Who directed the ferry film?"):
        assert _way(text).intent == aims.RESEARCH, text
    assert _way("Is the lighthouse closed on Sundays?").intent == aims.LOOKUP           # something of now: no reply from memory
    assert _way("When is the rent due?").intent == aims.LOOKUP           # no view and no fact of the world: what they keep may know it


def test_a_short_fact_in_a_conversation_is_its_own_search_words():
    look = Look(None, "", "t", datetime.now(UTC))
    begun, said = helper.Talk(begun=True), "Oh, the poor keeper. Who inherits the lighthouse, Ada or Bram?"
    made = helper.looks_for(helper.Way(aims.RESEARCH, request=outward.words_for(said)), look, begun, said)
    assert made.soon and made.question == "Who inherits the lighthouse, Ada or Bram?"
    spoken = Look(None, "", "t", datetime.now(UTC), only=helper.ONLY_WEB)          # the voice asks for the web when one search is not enough
    assert not helper.looks_for(helper.Way(aims.RESEARCH, request=made.question), spoken, begun, said).soon
    asked = "Look up who built the lighthouse of Porto"
    assert not helper.looks_for(helper.Way(aims.RESEARCH, request=asked), look, begun, asked).soon and not helper.looks_for(helper.Way(aims.RESEARCH, request=made.question), look, helper.Talk(), said).soon


async def test_no_model_words_the_search_of_such_a_fact():
    class Models:
        offline = False

        async def ask(self, *a, **k):
            raise AssertionError("a model was asked for search words")

    steps = []
    desk = SimpleNamespace(look=Look(None, "Who built the lighthouse of Porto?", "t", datetime.now(UTC), web=True, soon=True), models=Models(), survey=SimpleNamespace(usable=lambda: {"search_web"}),
                           begin=lambda *a: None, step=lambda *a, **k: steps.append(a), counted={})
    state = await web_steps.plan(desk, {}, {})
    assert [c.query for c in state["calls"]] == ["Who built the lighthouse of Porto?"] and desk.counted == {"of": "code"} and steps
