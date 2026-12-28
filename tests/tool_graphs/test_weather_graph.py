"""The weather, asked in a conversation (VOX-TLS-015). The tool server's answers are made up; nothing is sent."""
from __future__ import annotations

import pytest

pytest.importorskip("langgraph")

from app.local.connectors import executor as connectors  # noqa: E402
from app.local.memory_store import records as r  # noqa: E402
from app.local.memory_store.store import MemoryStore  # noqa: E402
from app.local.tool_graphs import weather  # noqa: E402
from app.local.tools import builtin, runtime  # noqa: E402
from app.local.tools.runtime import ToolFailed  # noqa: E402
from tests.test_client_turns import engine, model, rows, said, say  # noqa: E402, F401 - fixture


@pytest.mark.parametrize(("text", "place", "when", "wet"), [
    ("Hey Vox, what's the weather in Toronto?", "Toronto", "today", False),
    ("What's the weather", None, "today", False), ("how's the weather today", None, "today", False),
    ("what is the weather like in New York tomorrow", "New York", "tomorrow", False),
    ("what's the weather tomorrow in New York", "New York", "tomorrow", False),
    ("Will it rain on Friday in London, Ontario?", "London, Ontario", "friday", True),
    ("is it going to snow this weekend", None, "weekend", True),
    ("do I need an umbrella today", None, "today", True),
    ("weather in the Hague this week", "Hague", "week", False), ("Paris weather tomorrow", "Paris", "tomorrow", False),
    ("how cold is it outside", None, "today", False), ("what's the forecast for the next few days", None, "week", False),
    ("what's the temperature in Montréal", "Montréal", "today", False), ("will it be sunny tomorrow", None, "tomorrow", False)])
def test_a_question_about_the_weather_is_known_by_rule(text, place, when, wet):
    found = weather.match(None, text)
    assert (found.get("place"), found["when"], found["wet"]) == (place, when, wet)


@pytest.mark.parametrize("text", [
    "What was the weather yesterday", "how was the weather last week in Rome", "what's the temperature of the sun",
    "I like the weather here", "how hot is the sun", "will it work tomorrow", "is it cold brew", "tell me about weather balloons",
    "what's the weather like on Mars", "the weather is nice", "nice weather today", "remind me to check the weather",
    "should I wear a tie", "What is the capital of France?"])
def test_another_question_is_not(text):
    assert weather.match(None, text) is None


@pytest.mark.parametrize(("text", "is_one"), [
    ("Toronto", True), ("in Oslo please", True), ("I live in New York", True), ("no thanks", False),
    ("what do you mean", False), ("Toronto?", False), ("never mind", False), ("set a timer", False)])
def test_what_answers_the_question_for_a_place(text, is_one):
    assert weather.answers(text) is is_one


class Provider:
    """What the tool server says for a place, and what it was asked."""

    def __init__(self, monkeypatch) -> None:
        self.asked: list[tuple[str, str]] = []
        self.known = {"Oslo": "Oslo", "Toronto": "Toronto", "London, Ontario": "London, Ontario", "Bend, New Hampshire": "Bend, New Hampshire"}
        self.fails = None

        async def run(app, name, args, ctx):
            async def execute(checked):
                self.asked.append((checked["place"], checked["period"]))
                if self.fails or checked["place"] not in self.known:
                    raise ToolFailed(self.fails or "no_such_place")
                place = self.known[checked["place"]]
                summary = {"today": f"It's 3 degrees in {place} now, cloudy. Today: rain, high 5, low 1, 80% chance of rain or snow.",
                           "tomorrow": f"Tomorrow in {place}: clear, high 7, low -2.",
                           "week": f"It's 3 degrees in {place} now, cloudy. Thursday: rain, high 5, low 1. Friday: showers, high 6, low 2,"
                                   " 40% chance of rain or snow. Saturday: clear, high 8, low 0. Sunday: snow, high 1, low -4."}
                return {"summary": summary[checked["period"]], "source": "Open-Meteo.com", "result_count": 1}
            return await runtime.call(app, name, args, ctx, execute)

        monkeypatch.setattr(connectors, "run", run)


@pytest.fixture
def provider(monkeypatch):
    return Provider(monkeypatch)


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as (app, http):
        assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
        yield app, http


async def test_the_answer_comes_in_the_same_turn_with_no_model(running, model, provider):  # noqa: F811
    app, http = running
    answer = await say(http, "What's the weather in Toronto tomorrow?")
    assert (answer["route"], said(answer)) == ("weather", "Tomorrow in Toronto: clear, high 7, low -2.")
    assert model.asked == [] and provider.asked == [("Toronto", "tomorrow")]
    ((tool, status, args),) = await rows(app, "SELECT tool, status, args::text FROM tool_calls")
    assert (tool, status) == (builtin.WEATHER, "executed") and "Toronto" not in args


async def test_one_day_is_said_alone_and_rain_is_answered_first(running, model, provider):  # noqa: F811
    _app, http = running
    assert said(await say(http, "Will it rain in Oslo on Friday?")) == (
        "It might. Friday in Oslo: showers, high 6, low 2, 40% chance of rain or snow.")
    assert said(await say(http, "do I need an umbrella in Oslo today")).startswith("Yes, that looks likely. It's 3 degrees")
    assert said(await say(http, "weather in Oslo this weekend")) == "Saturday in Oslo: clear, high 8, low 0. Sunday: snow, high 1, low -4."


async def test_the_place_is_asked_for_once_and_the_answer_is_understood(running, model, provider):  # noqa: F811
    _app, http = running
    first = await say(http, "Will it rain tomorrow?")
    assert said(first) == weather.WHICH_PLACE and provider.asked == []
    second = await say(http, "Toronto", first["sessionId"])
    assert said(second) == "Probably not. Tomorrow in Toronto: clear, high 7, low -2."
    model.reply = ["A nice city."]
    assert (await say(http, "Toronto", first["sessionId"]))["route"] == "llm"        # nothing waits any more
    again = await say(http, "What's the weather?")
    model.reply = ["Paris."]
    assert said(await say(http, "What is the capital of France?", again["sessionId"])) == "Paris."


async def test_the_place_the_person_lives_in_is_used(running, model, provider):  # noqa: F811
    app, http = running
    await say(http, "Remember that I live in Oslo")
    assert said(await say(http, "What's the weather tomorrow?")) == "Tomorrow in Oslo: clear, high 7, low -2."
    await MemoryStore.for_app(app).write(r.NewItem(
        scope="person", type="semantic", subject="my sister", predicate="lives in", source_kind="turn",
        content="My sister lives in Toronto"), flagged=False)
    await say(http, "What's the weather tomorrow?")
    assert provider.asked[-1] == ("Oslo", "tomorrow")


async def test_a_region_said_without_a_comma_is_found_and_never_guessed(running, model, provider):  # noqa: F811
    _app, http = running
    assert said(await say(http, "weather in London Ontario tomorrow")) == "Tomorrow in London, Ontario: clear, high 7, low -2."
    assert said(await say(http, "weather in Bend New Hampshire tomorrow")).startswith("Tomorrow in Bend, New Hampshire")
    provider.asked.clear()
    assert said(await say(http, "what's the weather in Atlantis Under Water")) == weather.NO_SUCH_PLACE
    assert len(provider.asked) == 3


@pytest.mark.parametrize(("fails", "line"), [("unreachable", "I can't get the weather right now."),
                                             ("provider_refused", "I can't get the weather right now.")])
async def test_no_forecast_is_made_up(running, model, provider, fails, line):  # noqa: F811
    _app, http = running
    provider.fails = fails
    assert said(await say(http, "What's the weather in Oslo?")) == line
    assert model.asked == []


async def test_with_the_internet_turned_off_nothing_is_asked(running, model, provider):  # noqa: F811
    _app, http = running
    assert (await http.put("/v1/settings", json={"privacyMode": "offline"})).status_code == 200
    answer = await say(http, "What's the weather in Oslo?")
    assert provider.asked == [] and answer["route"] == "weather" and said(answer)


# ── for a screen ─────────────────────────────────────────────────────────────


async def _outcome(period: str, days: int):
    from datetime import date, timedelta
    from types import SimpleNamespace

    from app.local.tools import weather as service

    class Made:
        source = "Open-Meteo.com"

        async def find(self, place):
            return service.Place(place, 1.0, 2.0)

        async def forecast(self, _lat, _lon, _days):
            first = date(2026, 12, 28)          # a Monday
            return service.Forecast(3, "cloudy", tuple(service.Day(first + timedelta(days=n), "rain", 5 + n, n, 80 if n == 0 else None) for n in range(days)))
    result = await service.report(Made(), "Oslo", period)
    spec = next(t for t in builtin.FIRST_PARTY if t["name"] == builtin.WEATHER)
    assert set(result) <= set(spec["result"]["properties"])
    return SimpleNamespace(result=result)


async def test_the_card_has_the_numbers_of_the_days_that_were_asked_about():
    today = weather.card_of(await _outcome("today", 1))
    assert (today.place, today.now, today.sky, today.source) == ("Oslo", 3, "cloudy", "Open-Meteo.com")
    assert [(d.day.isoformat(), d.high, d.low, d.wet) for d in today.days] == [("2026-12-28", 5, 0, 80)]
    tomorrow = weather.card_of(await _outcome("tomorrow", 2), "tomorrow", "Probably not.")
    assert (tomorrow.now, [d.day.day for d in tomorrow.days], tomorrow.note) == (None, [29], "Probably not.")
    assert len(weather.card_of(await _outcome("week", 7), "week").days) == 7
    weekend = weather.card_of(await _outcome("week", 7), "weekend")
    assert ([f"{d.day:%A}" for d in weekend.days], weekend.now) == (["Saturday", "Sunday"], None)


def test_a_server_that_gives_no_numbers_gives_no_card():
    from types import SimpleNamespace
    for forecast in ({}, {"forecast": "not json"}, {"forecast": '{"place": "Oslo", "days": [{"day": "x"}]}'}, {"forecast": "[]"}):
        assert weather.card_of(SimpleNamespace(result={"summary": "x", "source": "y", **forecast})) is None


async def test_on_its_page_a_town_is_a_question(running, provider):
    _app, http = running
    answer = (await http.post("/v1/voice/turns", json={"text": "Toronto", "about": "weather"})).json()
    assert answer["route"] == "weather" and provider.asked == [("Toronto", "today")]
    answer = (await http.post("/v1/voice/turns", json={"text": "how are you", "about": "weather"})).json()
    assert answer["route"] == "about" and len(provider.asked) == 1
