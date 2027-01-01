"""Where a question or an order to search ends, when a remark runs on behind it without a mark (privacy rule 11). Invented lines. Rules alone: no engine, no model, no
database, no search."""
from types import SimpleNamespace

import pytest

from app.local.ask import aims, helper, nearby, outward


@pytest.mark.parametrize(("text", "goes"), [
    ("Find the nearest clinic I think I am pregnant", "Find the nearest clinic"), ("Google how to descale a kettle I ruined mine", "Google how to descale a kettle"), ("find a hotel near the harbour we are so tired", "find a hotel near the harbour"),
    ("find my flight I am late", "find my flight"), ("find a soup recipe so sad today", "find a soup recipe"), ("compare the prices of two phones mine broke", "compare the prices of two phones"), ("find a clinic I can hardly walk", "find a clinic"),
    ("Could you check online whether the ferry sails tomorrow my aunt is waiting", "Could you check online whether the ferry sails tomorrow"), ("Find me a recipe I could make tonight my knee hurts", "Find me a recipe I could make tonight"),
    # Nothing runs on: the order goes as it is.
    ("Find flights I can afford", "Find flights I can afford"), ("find me a recipe I could make tonight", "find me a recipe I could make tonight"), ("find the film that I saw last night", "find the film that I saw last night"), ("look up how old the universe is", "look up how old the universe is"),
    ("find out whether the harbour museum is open", "find out whether the harbour museum is open"), ("find a gift for my sister", "find a gift for my sister"), ("search for sleep tips", "search for sleep tips"), ("find a cheap hotel in Porto with a pool", "find a cheap hotel in Porto with a pool"),
])
def test_an_order_to_search_goes_without_the_remark_that_runs_on(text, goes):
    assert outward.words_for(text) == goes and not outward.unclear(text) and outward.aloud(text) == goes


UNCLEAR = ["find a doctor the baby is sick", "search for a plumber the kitchen is flooded", "find a lawyer she left me", "look up a book I read about lamps", "The baby cries search for a doctor online", "find a pharmacy open now everything hurts", "Find I am sick"]


def _way(text, monkeypatch, talk=None):
    monkeypatch.setattr(helper, "product_mode", lambda app: "personal")
    monkeypatch.setattr(helper.assembled, "on", lambda app: True)
    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(providers="ollama", profile="personal", one_vox=True)))
    talk = talk or helper.Talk()
    return helper.for_the_web(helper.decide(app, text, None, talk, names_own=False, narrowed=(), inside=False), talk, text)


@pytest.mark.parametrize("text", UNCLEAR)
def test_when_it_cannot_be_told_where_an_order_ends_nothing_goes_and_they_are_told(text, monkeypatch):
    assert outward.words_for(text) == outward.words_for(text, pressed=True) == outward.aloud(text) == "" and outward.unclear(text)
    way = _way(text, monkeypatch)
    assert way.intent == aims.TALK and way.told == outward.UNCLEAR_WRITTEN


async def test_the_line_is_the_whole_answer_and_no_model_is_asked():
    said = []
    made = await helper.answer(None, helper.Way(aims.TALK, told=outward.UNCLEAR_WRITTEN), None, None, None, helper.Talk(), "find a doctor the baby is sick", run="r", say=said.append, fine=lambda _l: True)
    assert made.answer == outward.UNCLEAR_WRITTEN and made.by_code and outward.UNCLEAR_WRITTEN in "".join(str(x) for x in said)


@pytest.mark.parametrize(("text", "goes"), [
    ("when does the pharmacy open my tooth hurts", "when does the pharmacy open"), ("My knee hurts. What is a meniscus?", "What is a meniscus?"), ("Am I ill?", "Am I ill?"), ("Why can't I focus?", "Why can't I focus?"), ("Do you think I talk too much?", "Do you think I talk too much?"),
    ("why is everyone so tired lately", "why is everyone so tired lately"), ("What do my books say about the tide?", "What do my books say about the tide?"), ("Tell me how paper was invented.", "Tell me how paper was invented."), ("recommend me one series for a cold night", "recommend me one series for a cold night"),
    ("Compare my rent with the rents in Porto", "Compare my rent with the rents in Porto"), ("harbour museum opening hours", "harbour museum opening hours"),
    # A yes is for a question, and there is none.
    ("my knee hurts when I run", ""), ("I watched the ferry leave and cried", ""), ("thanks, good night", ""), ("the baby is sick when does the clinic open", "")])
def test_a_yes_to_the_web_is_for_the_question_and_not_for_the_remark_beside_it(text, goes):
    assert outward.words_for(text, pressed=True) == goes


def test_a_press_for_which_nothing_may_go_is_answered_with_why():
    way = helper.for_the_web(helper.Way(aims.RESEARCH, request="find a doctor the baby is sick"), helper.Talk(), "yes, look on the web")
    assert way.told == outward.UNCLEAR_WRITTEN


async def test_no_card_offers_the_web_when_nothing_could_go():
    survey = SimpleNamespace(of_web=lambda: SimpleNamespace(usable=True))
    look = SimpleNamespace(inside=False)
    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(profile="personal"), profile=SimpleNamespace(mode="personal")))

    async def card(question):
        return await helper.next_card(app, helper.Way(aims.LOOKUP), helper.Talk(), survey, None, look, question=question, answered=False, looked=True)
    assert await card("my knee hurts when I run") is None and await card("What did I promise Ada?") is not None


@pytest.mark.parametrize(("text", "goes"), [
    ("My knee hurts. Any pharmacy near me?", "Any pharmacy in Porto"), ("any pharmacy near me my tooth hurts", "any pharmacy in Porto"), ("Find the nearest clinic I think I am pregnant", "Find clinic in Porto"), ("any good ramen place near me?", "any good ramen place in Porto"),
    ("We had a fight. Is there a quiet cafe near here open between 4-8 PM?", "Is there a quiet cafe in Porto"), ("is there anything I can eat near me", "is there anything I can eat in Porto")])
def test_the_map_gets_the_question_for_a_place_and_nothing_beside_it(text, goes, monkeypatch):
    way = _way(text, monkeypatch)
    assert nearby.request(way.places, "Porto") == goes and (way.places.window is not None) is ("4-8" in text)


@pytest.mark.parametrize("text", ["find a doctor near me the baby is sick", "Is there a school near me for my son?"])
def test_a_place_that_cannot_be_told_from_the_rest_is_not_looked_for(text, monkeypatch):
    way = _way(text, monkeypatch)
    assert way.places is None and way.told == outward.UNCLEAR_WRITTEN


def test_the_town_that_they_answer_with_is_only_the_town(monkeypatch):
    asked = helper.Talk(begun=True, open_place="My knee hurts. Any pharmacy near me?")
    way = _way("Oslo I am so tired", monkeypatch, asked)
    assert nearby.request(way.places, way.town) == "Any pharmacy in Oslo"


def test_a_film_or_a_place_that_a_rule_sends_goes_without_a_remark():
    assert outward.plain_question("New films this week") == "New films this week" and outward.plain_question("New films this week I feel low") == outward.plain_question("New films this week the baby is asleep") == ""
