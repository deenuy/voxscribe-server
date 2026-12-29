"""A tool's own page (VOX-CTL-006): what connects it, how it is set, its steps, how it did, and a real check."""
from __future__ import annotations

import pytest

pytest.importorskip("langgraph")

from app.local.tools import searxncrawl, web_search  # noqa: E402
from tests.test_client_turns import engine, model, say  # noqa: E402, F401 - fixture
from tests.tool_graphs.test_weather_graph import provider  # noqa: E402, F401 - fixture


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as (app, http):
        assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
        yield app, http


async def detail(http, tool: str) -> dict:
    r = await http.get(f"/v1/tools/{tool}")
    assert r.status_code == 200, r.text
    return r.json()


async def test_the_weather_says_how_it_is_connected_and_how_it_did(running, model, provider):  # noqa: F811
    _app, http = running
    fresh = await detail(http, "weather")
    assert fresh["connection"] == {"type": "mcp", "transport": "stdio", "server": "voxscribe-weather", "address": None,
                                   "provider": "Open-Meteo", "startedBy": "engine"}
    assert fresh["settings"][0] == {"label": "Provider", "value": None, "name": "VOXSCRIBE_WEATHER_PROVIDER", "choices": ["open-meteo"]}
    assert [s["name"] for s in fresh["steps"]] == ["understand", "ask", "do", "check", "say"]
    assert (fresh["lately"]["calls"], fresh["lately"]["last"]) == (0, None)
    await say(http, "what's the weather in Oslo")
    await say(http, "what's the weather in Atlantis")
    now = (await detail(http, "weather"))["lately"]
    assert (now["calls"], now["worked"], now["last"]["status"], now["last"]["errorCode"]) == (2, 1, "failed", "no_such_place")


async def test_a_check_asks_for_something_real_and_is_on_record(running, provider):  # noqa: F811
    _app, http = running
    found = (await http.post("/v1/tools/weather/check")).json()
    assert found["ok"] and found["sample"].startswith("It's 3 degrees in Toronto now")
    provider.fails = "unreachable"
    found = (await http.post("/v1/tools/weather/check")).json()
    assert (found["ok"], found["reasonCode"], found["sample"]) == (False, "unreachable", "I can't get the weather right now.")
    assert (await detail(http, "weather"))["lately"]["calls"] == 2


async def test_web_search_shows_both_of_its_parts_and_checks_each(running, monkeypatch):
    _app, http = running

    async def search(_q):
        return "1. CN Tower: 553 metres. (https://en.wikipedia.org/wiki/CN_Tower)"

    async def there():
        return True

    monkeypatch.setattr(web_search, "search", search)
    monkeypatch.setattr(web_search, "is_reachable", there)
    async def pages(urls):
        return {urls[0]: "Example Domain"}

    monkeypatch.setattr(web_search, "searxng_answers", there)
    monkeypatch.setattr(searxncrawl, "is_reachable", there)
    monkeypatch.setattr(searxncrawl, "read", pages)
    monkeypatch.setenv("VOXSCRIBE_SEARXNG_URL", "http://me:secret@127.0.0.1:8080/x")
    found = await detail(http, "web_search")
    assert found["kind"] == "mcp" and found["connection"]["server"] == "searxNcrawl, which asks SearXNG"
    assert found["sends"].endswith("to public search engines") and "write" in [s["name"] for s in found["steps"]]
    assert [s["name"] for s in found["settings"]][:2] == ["VOXSCRIBE_SEARXNG_URL", "VOXSCRIBE_CRAWLER_URL"] and "secret" not in str(found)
    parts = (await http.post("/v1/tools/web_search/check")).json()["parts"]
    assert [(p["label"], p["ok"]) for p in parts] == [("SearXNG answers", True), ("searxNcrawl reads a page", True), ("Web search", True)]


async def test_every_tool_has_a_page_and_a_check(running, provider):  # noqa: F811
    _app, http = running
    for tool in (await http.get("/v1/tools")).json()["tools"]:
        found = await detail(http, tool["id"])
        assert found["connection"]["type"] in ("mcp", "built_in", "helper", "http_api")
        if tool["id"] != "web_search":
            assert (await http.post(f"/v1/tools/{tool['id']}/check")).status_code == 200, tool["id"]
    assert (await http.get("/v1/tools/nonsense")).status_code == (await http.post("/v1/tools/nonsense/check")).status_code == 404


async def test_offline_a_check_sends_nothing(running, provider):  # noqa: F811
    _app, http = running
    assert (await http.put("/v1/settings", json={"privacyMode": "offline"})).status_code == 200
    found = (await http.post("/v1/tools/weather/check")).json()
    assert not found["ok"] and provider.asked == []
