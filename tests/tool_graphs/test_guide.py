"""What a tool's page tells a person to say and to do (VOX-CTL-006 items 11 to 14)."""
from __future__ import annotations

import pytest

pytest.importorskip("langgraph")

from app.local.tool_graphs import guide  # noqa: E402
from app.local.tools import apple, web_search  # noqa: E402
from app.local.tools.builtin import TOOLS  # noqa: E402
from tests.test_client_turns import engine, model, said, say  # noqa: E402, F401 - fixtures

ROUTES = {"calculator": "calculator", "weather": "weather", "web_search": "delegate", "reminders": "reminder", "timers": "reminder",
          "memory": ("remember", "recall"), "commitments": "commitment", "morning_brief": "brief", "book_library": "delegate",
          "apple-calendar-and-reminders": "apple"}


@pytest.fixture
async def running(throwaway_schema, monkeypatch, tmp_path):
    async def helper(_folder):
        return {"calendar": "granted", "reminders": "granted"}
    async def nothing(*_args, **_kwargs):
        return ""                      # and nobody asks the internet
    monkeypatch.setattr(apple, "status", helper)
    monkeypatch.setattr(web_search, "search", nothing)
    async with engine(throwaway_schema) as found:
        assert (await found[1].put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
        yield found


def test_every_tool_has_something_to_say_and_a_limit():
    ids = {t.id for t in TOOLS.values()} - {"added_connectors"}
    assert set(guide.EXAMPLES) == set(guide.LIMITS) == ids == set(ROUTES)


@pytest.mark.parametrize(("tool", "example"), [(t, e) for t, all_of in guide.EXAMPLES.items() for e in all_of])
async def test_the_assistant_answers_each_example_with_its_tool(running, model, tool, example):  # noqa: F811
    _app, http = running
    answer = await say(http, example.text)
    wanted = ROUTES[tool]
    assert answer["route"] in (wanted if isinstance(wanted, tuple) else (wanted,)), (answer["route"], said(answer))
    if example.effect == guide.ASK:
        assert said(answer).endswith("?")


@pytest.mark.parametrize(("helper", "access", "badge", "command"), [
    ("absent", {}, "Install helper", "./helper/install.sh"),
    ("installed", {}, "Start helper", "open"),
    ("running", {"calendar": "not_asked", "reminders": "not_asked"}, "Allow access", "open"),
    ("running", {"calendar": "granted", "reminders": "denied"}, "Allow access", "open"),
    ("running", {"calendar": "granted", "reminders": "granted"}, None, None)])
async def test_the_next_step_of_the_calendar_helper(running, monkeypatch, tmp_path, helper, access, badge, command):
    _app, http = running

    async def status(_folder):
        if helper != "running":
            raise apple.HelperGone(apple.ABSENT)
        return access
    monkeypatch.setattr(apple, "status", status)
    monkeypatch.setenv("HOME", str(tmp_path))
    if helper == "installed":
        (tmp_path / "Applications/VoxScribe Calendar Helper.app").mkdir(parents=True)
    found = (await http.get("/v1/tools/apple-calendar-and-reminders")).json()["guide"]
    setup = found["setup"]
    assert (setup["badge"] if setup else None) == badge and (command is None or setup["command"].startswith(command))
    assert [p["label"] for p in found["parts"]] == ["Helper", "Calendars", "Reminders"]
    assert found["parts"][0]["state"] == {"absent": "not_installed", "installed": "not_running", "running": "running"}[helper]


async def test_the_parts_of_the_others_say_what_is_missing(running):
    _app, http = running

    async def parts(tool):
        return {p["label"]: p["state"] for p in (await http.get(f"/v1/tools/{tool}")).json()["guide"]["parts"]}
    assert await parts("calculator") == {"Built in": "working", "Works offline": "yes"}
    assert (await parts("weather"))["Internet"] == "allowed"
    await http.put("/v1/settings", json={"privacyMode": "offline"})
    assert await parts("weather") == {"Internet": "off", "Server": "unknown"}
