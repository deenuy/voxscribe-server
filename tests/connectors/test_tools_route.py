"""GET /v1/tools (VOX-CTL, VOX-TLS): one entry per tool a person knows, derived from the registry and the
connector catalog, with the state the caller would meet."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from app.local.connectors import catalog, executor  # noqa: E402
from app.local.connectors.supervisor import Supervisor  # noqa: E402
from app.local.routers.tools import ToolList  # noqa: E402
from app.local.tools import builtin, listing, web_search  # noqa: E402
from app.local.tools.registry import default_registry  # noqa: E402
from app.local.tools.spec import ToolSpecError  # noqa: E402
from tests.connectors.library_service import LibraryService  # noqa: E402
from tests.voice.unit.apple_fakes import FakeHelper  # noqa: E402
from tests.voice.unit.tool_fakes import ToolPool, load_profile, settings  # noqa: E402

APPLE = "apple-calendar-and-reminders"
IDS = ["web_search", "reminders", "timers", "memory", "commitments", "morning_brief", "calculator", "weather",
       "google_maps", "book_library", APPLE, "things", "news_watch"]


@pytest.fixture
async def tools(monkeypatch):
    """tools(mode=, privacy=, env=, searching=, library=) -> the list by id."""
    made = []
    monkeypatch.setattr(executor, "FIRST_CHECK_S", 30)

    async def read(*, mode="personal", privacy="connectors", env=None, searching=True, library=None,
                   helper=None):
        async def reachable():
            assert privacy == "connectors" and mode == "personal", "asked while refused"
            return searching

        monkeypatch.setattr(web_search, "is_reachable", reachable)
        supervisor = Supervisor(catalog.CONNECTORS[:2], env or {})
        made.append(supervisor)
        app = SimpleNamespace(state=SimpleNamespace(
            store=SimpleNamespace(pool=ToolPool(privacy=privacy)), settings=settings(),
            profile=load_profile(mode), connectors=supervisor, secret_keys=None,
            apple_helper_dir=helper))
        if library is not None:
            app.state.connector_services = library
        rows = await listing.tools(app)
        ToolList(tools=rows)                                    # the shape the route promises
        assert [r["id"] for r in rows] == IDS
        return {r["id"]: r for r in rows}

    yield read
    for supervisor in made:
        await supervisor.close()


def states(rows) -> dict:
    return {i: (r["state"], r["reasonCode"]) for i, r in rows.items()}


async def test_one_entry_per_tool_with_every_action_of_the_registry(tools):
    rows = await tools()
    actions = [a["name"] for r in rows.values() for a in r["actions"]]
    # Each connector that was added has an entry of its own (test_added_connectors.py), and none was added here.
    assert sorted(actions) == sorted(s.name for s in default_registry().specs() if s.name != builtin.ADDED_CALL)
    assert [(a["name"], a["sideEffect"], a["confirm"]) for a in rows["reminders"]["actions"]] == [
        ("reminder.create", "write", "ask"), ("reminder.list", "read", "none"),
        ("reminder.cancel", "write", "ask")]
    assert {i: (r["kind"], r["network"], r["group"], r["connectorId"], r["needsSecret"])
            for i, r in rows.items()} == {
        "web_search": ("mcp", "remote", "web", None, False),
        "news_watch": ("builtin", "remote", "web", None, False),
        "reminders": ("builtin", "none", "everyday", None, False),
        "timers": ("builtin", "none", "everyday", None, False),
        "memory": ("builtin", "none", "everyday", None, False),
        "commitments": ("builtin", "none", "everyday", None, False),
        "morning_brief": ("builtin", "none", "everyday", None, False),
        "calculator": ("builtin", "none", "everyday", "calculator", False),
        "weather": ("mcp", "remote", "everyday", "weather", False),
        "google_maps": ("builtin", "remote", "places", "google_maps", True),
        "book_library": ("mcp", "local", "knowledge", "books", True),
        APPLE: ("builtin", "none", "calendar", None, False),
        "things": ("builtin", "none", "everyday", None, False)}


async def test_what_leaves_the_machine_is_said_in_plain_words(tools):
    assert {i: r["sends"] for i, r in (await tools()).items() if r["sends"] is not None} == {
        "weather": "The place you ask about, to Open-Meteo",
        "google_maps": "What you look for, the time you want, and your town or a saved address, to Google",
        "web_search": "The words you ask to look up, to public search engines",
        "news_watch": "The company or person and the event you asked for, to the news sources it named"}


async def test_the_states_of_a_new_engine(tools):
    assert states(await tools()) == {
        "web_search": ("ready", None), "reminders": ("ready", None), "timers": ("ready", None),
        "memory": ("ready", None), "commitments": ("ready", None), "morning_brief": ("ready", None),
        "calculator": ("ready", None), "weather": ("not_available", "not_configured"),
        "google_maps": ("needs_setup", "no_secret"),
        "book_library": ("needs_setup", "no_secret"), APPLE: ("needs_setup", "helper_absent"),
        "things": ("degraded", "device_away"), "news_watch": ("ready", None)}


async def test_offline_turns_off_what_leaves_the_device_and_nothing_else(tools):
    rows = states(await tools(privacy="offline", env={"VOXSCRIBE_WEATHER_PROVIDER": "open-meteo"}))
    assert rows["web_search"] == rows["weather"] == ("off", "privacy_offline")
    assert rows["calculator"] == rows["reminders"] == ("ready", None)


async def test_what_is_set_up_and_does_not_answer_is_degraded(tools):
    with LibraryService() as service:
        library = service.services()
    rows = states(await tools(searching=False, library=library))          # nothing listens there now
    assert rows["web_search"] == ("degraded", "unreachable")
    assert rows["book_library"] == ("degraded", "not_running")


async def test_a_credential_that_is_refused_is_a_thing_to_set_up_again(tools):
    with LibraryService() as service:
        rows = await tools(library=service.services("another-credential"))
        assert states(rows)["book_library"] == ("needs_setup", "credential_refused")
        assert states(await tools(library=service.services()))["book_library"] == ("ready", None)


async def test_the_calendar_helper_says_what_it_is_allowed(tools):
    helper = await FakeHelper().start()
    try:
        async def state():
            return states(await tools(helper=helper.folder))[APPLE]

        assert await state() == ("ready", None)
        helper.access["calendar"] = "denied"
        assert await state() == ("ready", None)                 # one of the two is enough
        helper.access["reminders"] = "not_asked"
        assert await state() == ("needs_setup", "not_permitted")
        helper.raw = b"nonsense\n"
        assert await state() == ("degraded", "bad_answer")
    finally:
        await helper.close()


@pytest.mark.parametrize("mode,available", [("senior_care", {"reminders", "timers"}),
                                            ("classroom", {"timers"})])
async def test_the_other_products_show_what_they_may_not_use(tools, mode, available):
    rows = states(await tools(mode=mode, env={"VOXSCRIBE_WEATHER_PROVIDER": "open-meteo"}))
    assert {i for i, (state, _) in rows.items() if state == "ready"} == available
    assert {state for state, _ in rows.values()} == {"ready", "not_available"}


def test_a_record_that_belongs_to_no_tool_stops_the_engine(monkeypatch):
    monkeypatch.delitem(builtin.TOOLS, "timer")
    with pytest.raises(ToolSpecError) as err:
        default_registry()
    assert err.value.field == "group"


def test_every_connector_serves_tools_of_the_registry():
    names = {s.name for s in default_registry().specs()}
    assert {t.name for c in catalog.CONNECTORS for t in c.tools} <= names
    assert executor.connector_of(builtin.TIMER_START) is None


async def test_over_http_it_needs_the_token(authed_client):
    answer = await authed_client.get("/v1/tools")
    assert answer.status_code == 200 and [t["id"] for t in answer.json()["tools"]] == IDS
    refused = await authed_client.get("/v1/tools", headers={"Authorization": ""})
    assert refused.status_code == 401
