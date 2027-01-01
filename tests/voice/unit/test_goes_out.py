"""Which spoken words reach the web (privacy rule 11, VOX-GOL-010): a question that needs a source, and nothing that somebody says about themselves.
Invented sentences. Rules, with everything behind them replaced: no engine, no database, no model, no search."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.local import outgoing
from app.local.agents import rules
from app.local.agents.library import words as library_words
from app.local.ask import outward
from app.local.tool_graphs import weather
from app.local.tools import builtin
from app.local.turns import background, closer, goes_out, one
from app.local.voice import delegate_lane as dl
from tests.voice.unit.fakes import policy_gate

APP = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(one_vox=True, providers="ollama")))


@pytest.fixture
def talk(monkeypatch):
    """A conversation whose earlier words the test sets."""
    here = SimpleNamespace(history=[], session_id="s")
    monkeypatch.setattr(goes_out, "current_session", lambda: here)
    monkeypatch.setattr(one, "current_session", lambda: here)
    monkeypatch.setattr(one.assembled, "on", lambda app: True)
    monkeypatch.setattr(goes_out.movies, "on", lambda app: True)

    def said(*texts):
        here.history = [m for t in texts for m in ({"role": "user", "content": t}, {"role": "assistant", "content": "I see."})]
    return said


@pytest.mark.parametrize("said", [
    # No mark between a remark and the question: they cannot be told apart.
    "My tooth hurts when does the pharmacy open", "My tooth hurts when does the pharmacy open?", "The baby cries when does the pharmacy open?", "When does the pharmacy open my tooth hurts",
    "When does the pharmacy open the baby cries all night", "When does the pharmacy open it is so cold here", "Who won the match today I missed it", "What's the latest on the strike we are so worried",
    "Find a doctor the baby is sick", "Search for a plumber the kitchen is flooded", "Is there a pharmacy near me my tooth hurts", "any good soup near here we had a fight",
    # Remarks, feelings, greetings and statements, also with a word in them that began a search.
    "I found my keys today", "My current job is boring", "I got good news today", "The latest thing with my neighbour was awful", "Hello there, good evening", "I fixed the gate and my back aches", "I am searching for the right colour",
    "I feel old. Is that normal?", "My knee hurts. Is my knee broken?"])
def test_nothing_personal_goes_out(talk, said):
    assert goes_out.words(APP, said) == "" and goes_out.held(said) == ""


@pytest.mark.parametrize(("said", "goes"), [
    ("My tooth hurts. When does the pharmacy open?", "When does the pharmacy open?"), ("My knee hurts. What is the price of gold?", "What is the price of gold?"), ("Who won the match today?", "Who won the match today?"),
    ("What's the latest news?", "What's the latest news?"), ("Tell me the latest news about the ferry strike", "the latest news about the ferry strike"), ("Do you know who directed The Quiet Harbour?", "who directed The Quiet Harbour?"),
    ("Look up flights to Lisbon", "Look up flights to Lisbon"), ("Look up when the pharmacy opens I feel sick", "Look up when the pharmacy opens"), ("Find me a soup recipe I am so sad", "Find me a soup recipe"), ("Any news about the launch?", "Any news about the launch?"), ("I had a long day. Find me a good soup recipe.", "Find me a good soup recipe."), ("Is there a pharmacy near me?", "Is there a pharmacy near me?"),
    ("any good soup near here", "any good soup near here"), ("I had a long day. Any pharmacy near me?", "Any pharmacy near me?"), ("Oh no, the poor keeper. Who becomes the boss at the end of The Quiet Harbour? Do you remember?", "Who becomes the boss at the end of The Quiet Harbour?")])
def test_a_question_that_needs_a_source_goes_alone(talk, said, goes):
    assert goes_out.words(APP, said) == goes


@pytest.mark.parametrize(("before", "said", "goes"), [
    ("My tooth hurts. When does the pharmacy open?", "Yes, look it up.", "When does the pharmacy open?"), ("How do bees find their way?", "Search the web for that, please", "How do bees find their way?"),
    ("My tooth hurts when does the pharmacy open", "Look it up please", ""), ("I feel so alone.", "Can you look that up?", "")])
def test_look_it_up_is_a_yes_for_the_question_before_and_for_nothing_else(talk, before, said, goes):
    talk("What a week.", before)
    assert goes_out.words(APP, said) == goes


def test_a_work_that_they_named_goes_by_its_title_and_not_by_what_they_said_about_it(talk):
    talk("I finished The Quiet Harbour and I cried all night.")
    assert goes_out.words(APP, "Who made that series?") == "Who made The Quiet Harbour?"
    assert goes_out.words(APP, "I finished The Paper Boat. Who made that series?") == "Who made The Paper Boat?"
    for said in ("I saw Ada yesterday.", "I watched Ada sleep.", "I watched The Paper Boat and Ada cried."):        # a person is no title, and where one may follow nothing is taken
        talk(said)
        assert "Ada" not in goes_out.words(APP, "Who made that series?")


def test_the_reply_models_words_go_only_when_it_was_given_nothing_but_the_question(talk):
    assert goes_out.marked(APP, "Who took the cup home?", "who won the cup this year", knows=False) == "who won the cup this year"
    assert goes_out.marked(APP, "Who took the cup home?", "who won the cup that Ada with the bad knee wanted", knows=True) == "Who took the cup home?"
    assert goes_out.marked(APP, "My knee hurts who took the cup home", "who won the cup", knows=False) == ""


@pytest.mark.parametrize(("said", "goes"), [("make it office chairs", "make it office chairs"), ("No, search for office chairs", "No, search for office chairs"), ("the dog ran away", ""), ("make it stop I feel sick", "")])
def test_a_look_up_that_runs_is_changed_by_an_order_and_not_by_a_remark(talk, said, goes):
    assert goes_out.changed(APP, said) == goes and (not goes or goes_out.held(goes_out.changed(APP, said)) == goes)


def test_a_question_goes_on_with_what_went_out_before_and_an_answer_is_used_only_when_it_is_a_wish():
    assert goes_out.after("What is the price of gold?", "And tomorrow?") == "What is the price of gold, And tomorrow?"
    assert goes_out.after("What is the price of gold?", "And I feel better?") == goes_out.after(None, "And tomorrow?") == ""
    assert goes_out.wish("thriller") == "thriller" and goes_out.wish("I'm too sad for a thriller") == ""


@pytest.mark.parametrize(("said", "place"), [
    ("What's the weather like in Lisbon I feel so tired", "Lisbon"), ("Will it rain in Porto tomorrow I have a funeral", "Porto"), ("What's the weather in Porto?", "Porto"),
    ("What's the weather like in New York", "New York"), ("What's the weather in Lisbon the baby is sick", None)])
def test_only_the_place_goes_to_the_forecast(said, place):
    found = weather.match(None, said)
    assert found.get("place") == place and found.get("unclear", False) is (place is None)


def test_when_it_cannot_be_told_where_the_place_ends_they_are_asked():
    talk = SimpleNamespace(args={"when": "today", "unclear": True}, asked=False, app=None, words="")
    assert asyncio.run(weather.understand(talk)) == weather.ASK


def test_the_search_words_of_a_background_run_hold_nothing_that_was_not_asked_for():
    asked = "find the opening hours of the harbour museum"
    assert outgoing.made(asked, "harbour museum opening hours 2027") == "harbour museum opening hours 2027"
    assert outgoing.made(asked, "museum hours insomnia alone") == asked
    assert outgoing.made("I feel awful find the harbour museum", "harbour museum") == ""
    assert rules.web_search("My knee hurts. When does the museum open?") == rules.Call(builtin.WEB_SEARCH, {"query": "When does the museum open"})
    assert rules.web_search("I feel so alone") is None and rules.web_search("search the web for lamps").args == {"query": "lamps"}


class _Lane:
    def __init__(self) -> None:
        self.sent = []

    def submit(self, request, **_kw):
        self.sent.append(request)
        return SimpleNamespace(task_id="t", request=request, status=dl.TaskStatus.RUNNING, error=None)


def _hand_over(monkeypatch, request):
    async def none(*_a, **_kw):
        return None

    monkeypatch.setattr(background.tool_runtime, "preflight", none)
    monkeypatch.setattr(background.runs, "hand_over", none)
    lane = _Lane()
    return asyncio.run(background.hand_over(APP, lane, request, said=request, session_id="s", turn_id="t")), lane.sent


def test_whoever_hands_work_over_only_allowed_words_reach_the_search(talk, monkeypatch):
    done, sent = _hand_over(monkeypatch, "my knee hurts and I am so tired what is the latest news")
    assert done.refusal == goes_out.UNCLEAR and sent == []
    done, sent = _hand_over(monkeypatch, "My knee hurts. What is the latest news on the ferry strike?")
    assert done.refusal is None and sent == ["What is the latest news on the ferry strike?"]
    done, sent = _hand_over(monkeypatch, "make it office chairs")          # a changed search that came by the way of work on their own things
    assert done.refusal is None and sent == ["make it office chairs"]
    assert _hand_over(monkeypatch, "make it stop my tooth hurts")[1] == []
    _, sent = _hand_over(monkeypatch, goes_out.Out("films this week (thriller)"))
    assert sent == ["films this week (thriller)"]


def test_an_offer_to_look_it_up_is_for_the_question_and_is_not_made_when_nothing_may_go(monkeypatch):
    async def yes(*_a):
        return True

    async def name(*_a, **_kw):
        return ""

    monkeypatch.setattr(closer.style, "spoken", name)
    monkeypatch.setattr(closer.companion, "is_topic", lambda _t: False)
    monkeypatch.setattr(closer.general, "fits", lambda _t: True)
    monkeypatch.setattr(closer.SpokenCloser, "_can_search", yes)
    offers = closer.SpokenCloser(APP)
    assert asyncio.run(offers.line("a", None, "My knee hurts. How do tides work?", "llm", "The moon pulls the sea.")).endswith("?")
    wanted = offers.answered("a", "yes please", None)
    assert wanted == "search the web for How do tides work" and isinstance(wanted, goes_out.Out)
    line = asyncio.run(offers.line("b", None, "I feel old how do tides work", "llm", "The moon pulls the sea."))
    assert not offers.has_pending("b") and not (line or "").endswith("?")


def test_the_library_gets_its_question_whole_and_the_honest_line_may_be_said():
    assert library_words.read("What do my books say about rest?").subject == "rest"
    gate = policy_gate()
    assert all(gate.check(s, ()).decision == "pass" for s in ("I didn't look that up, because I couldn't tell your question from the rest.", "Say just the question, and I'll search for it."))
    assert outward.orders("Look up the ferry I feel sick") and not outward.orders("I feel sick")
