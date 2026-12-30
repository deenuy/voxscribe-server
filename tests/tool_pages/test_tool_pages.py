"""The page of a tool (VOX-CTL-006, VOX-TLS-028, ADR 0008), over HTTP and a real socket to a stand-in calendar helper.
Nothing leaves the machine and no real calendar is touched."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("langgraph")

from app.local import machine  # noqa: E402
from app.local.agents.rules import plan  # noqa: E402
from app.local.tool_pages import apple as apple_page  # noqa: E402
from app.local.tool_pages import page  # noqa: E402
from app.local.tools import web_search  # noqa: E402
from app.local.tools.builtin import TOOLS  # noqa: E402
from app.local.tools.registry import default_registry  # noqa: E402
from app.local.turns import client_sessions  # noqa: E402
from tests.test_client_turns import engine, model, rows, said  # noqa: E402, F401 - fixtures
from tests.voice.unit.apple_fakes import FakeHelper, event, reminder  # noqa: E402

APPLE = "/v1/tools/apple-calendar-and-reminders"
ROUTES = {"calculator": "calculator", "weather": "weather", "google_maps": "maps", "web_search": "delegate", "reminders": "reminder", "timers": "reminder",
          "memory": "remember recall", "commitments": "commitment", "morning_brief": "brief", "book_library": "delegate",
          "apple-calendar-and-reminders": "apple", "things": "things", "news_watch": "watch"}


@pytest.fixture
async def helper():
    fake = await FakeHelper().start()
    yield fake
    await fake.close()


@pytest.fixture
async def running(throwaway_schema, monkeypatch, helper, tmp_path):
    async def nothing(*_args, **_kwargs):
        return ""
    monkeypatch.setattr(web_search, "search", nothing)
    monkeypatch.setattr(machine, "_name", "Mac mini")
    monkeypatch.setenv("HOME", str(tmp_path))
    async with engine(throwaway_schema) as (app, http):
        app.state.apple_helper_dir = helper.folder
        assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
        yield app, http


async def guide(http, path=APPLE) -> dict:
    return (await http.get(path)).json()["guide"]


async def turn(http, text, session=None, **more) -> dict:
    r = await http.post("/v1/voice/turns", json={"text": text, "sessionId": session, "turnId": str(uuid.uuid4()), "screen": True, **more})
    assert r.status_code == 200, r.text
    return r.json()


def tomorrow(hour: int) -> str:
    return (datetime.now(UTC) + timedelta(days=1)).replace(hour=hour, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── the framework ────────────────────────────────────────────────────────────


def test_every_tool_has_a_profile_that_names_each_of_its_records():
    assert set(page.PROFILES) == set(ROUTES) == {t.id for t in TOOLS.values()} - {"added_connectors"}
    named = [record for p in page.PROFILES.values() for record in p.can]
    assert sorted(named) == sorted(s.name for s in default_registry().specs() if s.name != "added.call")
    assert all(p.limits and p.examples for p in page.PROFILES.values())


@pytest.mark.parametrize(("tool", "example"), [(p.id, e) for p in page.PROFILES.values() for e in p.examples])
async def test_the_assistant_answers_each_example_with_its_tool(running, model, tool, example):  # noqa: F811
    _app, http = running
    if tool == "book_library":                                                   # a run answers it: tests/agents/test_answer_cards.py
        assert plan(example.text, about=tool) is not None
        return
    answer = await turn(http, example.text, about=tool)                          # as the page sends it
    assert answer["route"] in ROUTES[tool].split(), (answer["route"], said(answer))
    if tool == "things":                                                         # its previews: test_things.py, with a Mac
        return
    previews = [c for c in answer.get("cards", []) if c["kind"] == "preview"]
    assert len(previews) == (1 if example.effect == "ask" else 0)


# ── health: each part by itself ──────────────────────────────────────────────


@pytest.mark.parametrize(("calendar", "reminders", "badge", "works"), [
    ("granted", "granted", None, {"calendar", "reminders"}), ("granted", "not_asked", "Allow access", {"calendar"}),
    ("granted", "denied", "Allow access", {"calendar"}), ("denied", "granted", "Allow access", {"reminders"}),
    ("not_asked", "not_asked", "Allow access", set()), ("write_only", "restricted", "Allow access", set())])
async def test_calendars_and_reminders_work_without_each_other(running, helper, calendar, reminders, badge, works):
    _app, http = running
    helper.access = {"calendar": calendar, "reminders": reminders}
    found = await http.get(APPLE)
    g = found.json()["guide"]
    assert [(p["label"], p["state"]) for p in g["parts"]] == [("Helper", "running"), ("Calendars", calendar), ("Reminders", reminders)]
    assert (g["setup"] or {}).get("badge") == badge and g["runsOn"] == "Mac mini"
    usable = {("calendar" if "calendar" in a["name"] else "reminders") for a in g["can"] if a["available"]}
    assert usable == works and found.json()["state"] == ("ready" if works else "needs_setup")
    assert {e["available"] for e in g["examples"] if "Reminders" in e["text"]} == {"reminders" in works}


async def test_whether_it_is_installed_is_not_guessed_from_the_socket(running, helper, tmp_path):
    _app, http = running
    await helper.stop()
    assert (await guide(http))["parts"][0]["state"] == "not_installed"
    app = tmp_path / "Applications/VoxScribe Calendar Helper.app/Contents/MacOS"
    app.mkdir(parents=True)
    (app / "calendar-helper").touch()
    g = await guide(http)
    assert (g["parts"][0]["state"], g["setup"]["badge"], g["parts"][1]["state"]) == ("not_running", "Start helper", "unknown")


@pytest.mark.parametrize(("harm", "state", "badge"), [
    (lambda h: setattr(h, "raw", b"not json\n"), "outdated", "Update helper"),
    (lambda h: (h.folder / "token").chmod(0o644), "untrusted", "Restart helper"),
    (lambda h: setattr(h, "delay_s", 30), "not_answering", "Start helper")])
async def test_a_helper_that_misbehaves_is_told_apart(running, helper, monkeypatch, harm, state, badge):
    _app, http = running
    monkeypatch.setattr(apple_page.apple, "STATUS_S", 0.2)
    harm(helper)
    g = await guide(http)
    assert (g["parts"][0]["state"], g["setup"]["badge"]) == (state, badge)
    assert not any(a["available"] for a in g["can"])
    assert helper.token not in str(g)


# ── the check: a real read, and only counts ──────────────────────────────────


async def test_a_check_reads_and_changes_nothing_and_tells_no_title(running, helper):
    app, http = running
    helper.events = [event("Secret lunch", tomorrow(1), tomorrow(2))]
    helper.reminders = [reminder("Secret milk"), reminder("Secret tea", id="r2")]
    done = await http.post(f"{APPLE}/check")
    assert [(p["label"], p["ok"]) for p in done.json()["parts"]] == [("Calendars", True), ("Reminders", True)]
    assert done.json()["ok"] and done.json()["parts"][1]["sample"] == "2 open"
    assert "Secret" not in done.text and set(helper.ops) <= {"status", "events", "reminders"} and helper.made == {}
    assert "Secret" not in str(await rows(app, "SELECT row_to_json(t)::text FROM tool_calls t"))


async def test_a_check_with_one_half_refused_is_good_and_with_both_it_is_not(running, helper):
    _app, http = running
    helper.access = {"calendar": "granted", "reminders": "denied"}
    helper.error = None

    def answer(asked):
        import json
        ok = asked["op"] in ("status", "events")
        result = helper.access if asked["op"] == "status" else {"events": [], "truncated": False}
        return (json.dumps({"v": 1, "id": asked["id"], "ok": True, "result": result} if ok
                           else {"v": 1, "id": asked["id"], "ok": False, "error": "not_permitted"}) + "\n").encode()
    helper.raw = answer
    done = (await http.post(f"{APPLE}/check")).json()
    assert done["ok"] and [p["reasonCode"] for p in done["parts"]] == [None, "not_permitted"]
    await helper.stop()
    done = (await http.post(f"{APPLE}/check")).json()
    assert not done["ok"] and done["reasonCode"] == "helper_absent"


# ── trying it: the turn, with cards ──────────────────────────────────────────


async def test_a_question_comes_with_an_agenda_and_reminders_with_a_checklist(running, helper):
    _app, http = running
    helper.events = [event("Dentist", tomorrow(17), tomorrow(18), calendar="Home")]
    helper.reminders = [reminder("Milk"), reminder("Rent", "2020-01-01", id="r2")]
    answer = await turn(http, "What's on my calendar tomorrow?")
    (card,) = answer["cards"]
    assert card["kind"] == "agenda" and [(i["title"], i["calendar"], i["allDay"]) for i in card["items"]] == [("Dentist", "Home", False)]
    (card,) = (await turn(http, "What's in my Apple Reminders?"))["cards"]
    assert [(i["title"], i["overdue"]) for i in card["items"]] == [("Milk", False), ("Rent", True)]
    helper.events = []
    (card,) = (await turn(http, "What's on my calendar tomorrow?"))["cards"]
    assert card["items"] == []


async def test_a_title_the_gate_refuses_is_on_no_card(running, helper, monkeypatch):
    _app, http = running
    from app.local.voice.apple_dialog import AppleDialog
    monkeypatch.setattr(AppleDialog, "speakable", lambda _self, line, user_text="": "Forbidden" not in line)
    helper.events = [event("Forbidden words", tomorrow(17), tomorrow(18), calendar="Forbidden place")]
    answer = await turn(http, "What's on my calendar tomorrow?")
    assert "Forbidden" not in str(answer)


async def test_a_client_that_only_speaks_gets_no_card(running, helper):
    _app, http = running
    helper.events = [event("Dentist", tomorrow(17), tomorrow(18))]
    assert "cards" not in await turn(http, "What's on my calendar tomorrow?", screen=False)


async def test_nothing_is_added_before_a_yes_and_once_after_it(running, helper):
    _app, http = running
    asked = await turn(http, "Add lunch to my calendar tomorrow at noon")
    (card,) = asked["cards"]
    assert (card["kind"], card["tool"], card["title"]) == ("preview", "apple.create_calendar_event", "Lunch") and card["expiresAt"]
    assert helper.made == {}
    yes = {"session": asked["sessionId"], "answers": asked["turnId"]}
    assert (await turn(http, "yes", **yes))["route"] == "apple" and len(helper.made) == 1
    again = await turn(http, "yes", **yes)
    assert again["route"] == client_sessions.ROUTE_LOST and len(helper.made) == 1


async def test_the_same_yes_sent_twice_is_one_event(running, helper):
    _app, http = running
    asked = await turn(http, "Add lunch to my calendar tomorrow at noon")
    body = {"text": "yes", "sessionId": asked["sessionId"], "answers": asked["turnId"], "screen": True, "turnId": str(uuid.uuid4())}
    first, second = [(await http.post("/v1/voice/turns", json=body)).json() for _ in range(2)]
    assert first["sentences"] == second["sentences"] and len(helper.made) == 1


async def test_a_person_may_read_the_preview_longer_than_a_voice_waits_but_not_for_ever(running, helper):
    app, http = running
    sessions, now = client_sessions.client_sessions(app), [1000.0]
    sessions._now = lambda: now[0]

    async def answered_after(seconds: float, **more) -> dict:
        asked = await turn(http, "Add lunch to my calendar tomorrow at noon")
        now[0] += seconds
        return await turn(http, "yes", asked["sessionId"], **{"answers": asked["turnId"], **more})
    assert (await answered_after(60))["route"] == "apple" and len(helper.made) == 1
    assert (await answered_after(client_sessions.SCREEN_ANSWER_S + 1))["route"] == client_sessions.ROUTE_LOST
    assert (await answered_after(1, answers=str(uuid.uuid4())))["route"] == client_sessions.ROUTE_LOST       # another preview
    assert len(helper.made) == 1


async def test_no_and_other_words_add_nothing(running, helper, model):  # noqa: F811
    _app, http = running
    for words in ("no", "what is 18 percent of 240"):
        asked = await turn(http, "Add lunch to my calendar tomorrow at noon")
        await turn(http, words, asked["sessionId"], **({"answers": asked["turnId"]} if words == "no" else {}))
        await turn(http, "yes", asked["sessionId"], answers=asked["turnId"])
    assert helper.made == {}


async def test_a_permission_taken_back_between_the_preview_and_the_yes(running, helper):
    _app, http = running
    asked = await turn(http, "Add lunch to my calendar tomorrow at noon")
    helper.access = {"calendar": "denied", "reminders": "granted"}
    helper.error = "not_permitted"
    answer = await turn(http, "yes", asked["sessionId"], answers=asked["turnId"])
    assert helper.made == {} and "added" not in said(answer).lower().replace("nothing was added", "")


async def test_vox_own_reminders_have_a_preview_too(running):
    _app, http = running
    asked = await turn(http, "Remind me tomorrow at nine in the morning to water the plants")
    (card,) = asked["cards"]
    assert card["tool"] == "reminder.create" and "water the plants" in card["title"].lower()
    assert (await http.get("/v1/reminders")).json()["items"] == []
    await turn(http, "yes", asked["sessionId"], answers=asked["turnId"])
    assert len((await http.get("/v1/reminders")).json()["items"]) == 1


# ── what is there now, and the engine's part of the setup ────────────────────


async def now(http, tool="apple-calendar-and-reminders") -> list[dict]:
    r = await http.get(f"/v1/tools/{tool}/now")
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def test_the_page_shows_the_real_entries_or_that_there_are_none(running, helper):
    _app, http = running
    calendar, reminders = await now(http)
    assert (calendar["card"]["items"], reminders["card"]["items"]) == ([], []) and "Nothing is on your calendar" in calendar["empty"]
    helper.events, helper.reminders = [event("Dentist", tomorrow(17), tomorrow(18))], [reminder("Milk")]
    calendar, reminders = await now(http)
    assert [i["title"] for i in calendar["card"]["items"] + reminders["card"]["items"]] == ["Dentist", "Milk"]
    helper.access = {"calendar": "denied", "reminders": "denied"}
    assert await now(http) == []                                                # not asked, and nothing old is shown


async def test_the_engines_own_tools_show_what_is_stored(running):
    _app, http = running
    for tool in ("reminders", "timers", "commitments", "memory", "morning_brief"):
        for item in await now(http, tool):
            assert item["empty"] and not item["card"].get("items") and not item["card"].get("text"), (tool, item)
    await turn(http, "Remember that my bike is blue")
    await turn(http, "Set a timer for ten minutes")
    await http.post("/v1/commitments", json={"direction": "i_owe", "what": "the drawings", "person": "Sam"})
    assert "bike is blue" in str(await now(http, "memory"))
    assert len((await now(http, "timers"))[0]["card"]["items"]) == 1 and (await now(http, "reminders"))[0]["card"]["items"] == []
    assert (await now(http, "commitments"))[0]["card"]["items"][0]["title"] == "the drawings"
    assert await now(http, "calculator") == [] and "Set your town" in (await now(http, "weather") or [{"empty": "Set your town"}])[0]["empty"]


@pytest.mark.parametrize(("access", "opened"), [
    ({"calendar": "not_asked", "reminders": "not_asked"}, "VoxScribe Calendar Helper.app"),
    ({"calendar": "denied", "reminders": "granted"}, "Privacy_Calendars"), ({"calendar": "granted", "reminders": "denied"}, "Privacy_Reminders"),
    ({"calendar": "granted", "reminders": "granted"}, None)])
async def test_the_button_opens_one_fixed_window_and_nothing_else(running, helper, monkeypatch, tmp_path, access, opened):
    _app, http = running
    calls = []

    class Done:
        async def wait(self):
            return 0

    start = apple_page.asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        if args[0] != "/usr/bin/open":                                            # a tool server of the engine's
            return await start(*args, **kwargs)
        calls.append(args)
        return Done()
    monkeypatch.setattr(apple_page.asyncio, "create_subprocess_exec", spawn)
    helper.access = access
    assert (await http.post(f"{APPLE}/setup")).json() == {"ok": False} and calls == []       # not installed: nothing to open
    app = tmp_path / "Applications/VoxScribe Calendar Helper.app/Contents/MacOS"
    app.mkdir(parents=True)
    (app / "calendar-helper").touch()
    assert (await http.post(f"{APPLE}/setup")).json() == {"ok": opened is not None}
    assert len(calls) == (opened is not None) and all(c[0] == "/usr/bin/open" and opened in c[1] for c in calls)
    assert (await http.post("/v1/tools/calculator/setup")).json() == {"ok": False}


@pytest.mark.parametrize("text", ["Remind me on my upcoming appointments in calendar for next week", "Can you help me understand what are the upcoming appointments?"])
async def test_the_owners_own_words_reach_the_calendar(running, helper, text):
    _app, http = running
    answer = await turn(http, text)
    assert answer["route"] == "apple" and "nothing on your calendar" in said(answer)
    assert (await http.get("/v1/reminders")).json()["items"] == []


async def test_remind_me_is_talk_and_add_a_reminder_is_a_task(running, helper):
    _app, http = running
    assert (await turn(http, "remind me what's on tomorrow"))["route"] == "apple"
    asked = await turn(http, "add a reminder to call Sam tomorrow at five in the afternoon")
    assert asked["route"] == "reminder" and "Shall I set it?" in said(asked)
    assert (await http.get("/v1/reminders")).json()["items"] == []          # read back, not set



# ── typed on the tool's own page ─────────────────────────────────────────────

CALENDAR = "apple-calendar-and-reminders"


async def test_a_preview_on_the_page_answers_only_its_own_yes(running, helper):
    _app, http = running
    asked = await turn(http, "Add lunch to my calendar tomorrow at noon", about=CALENDAR)
    (card,) = asked["cards"]
    assert card["kind"] == "preview" and helper.made == {}
    session = asked["sessionId"]
    other = await turn(http, "yes", session, about=CALENDAR, answers=str(uuid.uuid4()))
    assert other["route"] == client_sessions.ROUTE_LOST and helper.made == {}
    asked = await turn(http, "Add lunch to my calendar tomorrow at noon", session, about=CALENDAR)
    done = await turn(http, "yes", session, about=CALENDAR, answers=asked["turnId"])
    assert done["route"] == "apple" and len(helper.made) == 1
    asked = await turn(http, "Add dinner to my calendar tomorrow at noon", session, about=CALENDAR)
    assert "won't" in said(await turn(http, "no", session, about=CALENDAR, answers=asked["turnId"])) and len(helper.made) == 1


async def test_another_question_drops_the_preview_and_is_still_about_the_tool(running, helper):
    _app, http = running
    helper.events = [event("Dentist", tomorrow(17), tomorrow(18))]
    asked = await turn(http, "Add lunch to my calendar tomorrow at noon", about=CALENDAR)
    answer = await turn(http, "What's on my calendar tomorrow?", asked["sessionId"], about=CALENDAR)
    assert [c["kind"] for c in answer["cards"]] == ["agenda"] and helper.made == {}
    asked = await turn(http, "Add lunch to my calendar tomorrow at noon", asked["sessionId"], about=CALENDAR)
    answer = await turn(http, "set a timer for one minute", asked["sessionId"], about=CALENDAR)
    assert answer["route"] == "about" and helper.made == {}


async def test_the_page_of_the_calendar_knows_which_reminders_are_meant(running, helper):
    _app, http = running
    helper.reminders = [reminder("Milk")]
    (card,) = (await turn(http, "What reminders do I have?", about=CALENDAR))["cards"]
    assert [i["title"] for i in card["items"]] == ["Milk"]
    (card,) = (await turn(http, "What reminders do I have?", about="reminders"))["cards"]
    assert card["items"] == []                                                  # Vox's own


async def test_a_tool_that_does_not_answer_is_trouble(running, helper):
    _app, http = running
    await helper.stop()
    answer = await turn(http, "What's on my calendar tomorrow?", about=CALENDAR)
    assert [c["kind"] for c in answer["cards"]] == ["trouble"] and "calendar" in said(answer)
