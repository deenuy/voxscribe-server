"""Things on the person's own Mac (VOX-TLS-029): the line to it, the words, and the page. Made-up to-dos only."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

pytest.importorskip("langgraph")

from app.local.devices import link  # noqa: E402
from app.local.tools import builtin, things  # noqa: E402
from app.local.turns import client_sessions  # noqa: E402
from app.local.voice import things_dialog as words  # noqa: E402
from app.local.voice.things_dialog import ThingsDialog, match  # noqa: E402
from tests.devices_fakes import FakeMac, todo  # noqa: E402
from tests.test_client_turns import engine, model, rows, said  # noqa: E402, F401 - fixtures
from tests.test_tenancy import keys, tenant_engine  # noqa: E402, F401 - fixtures
from tests.tool_pages.test_tool_pages import turn  # noqa: E402

THINGS = "/v1/tools/things"


@pytest.fixture
async def running(throwaway_schema, monkeypatch):
    monkeypatch.setattr(link, "HOLD_S", 0.2)
    monkeypatch.setattr(link.DeviceLinks.poll, "__kwdefaults__", {"hold_s": 0.2})
    async with engine(throwaway_schema) as found:
        yield found


@pytest.fixture
async def mac(running):
    async with FakeMac(running[1]) as fake:
        fake.lists = {"today": [todo("Call Sam"), todo("Renew passport", deadline="2020-01-01", tags=["Admin"])], "tomorrow": [],
                      "Subscriptions": [todo("Music - $12.42", every=[1, "month"]), todo("Cloud - $2.58", every=[1, "month"]),
                                        todo("Domain - 30.00", every=[1, "year"]), todo("Music - $12.42", when="2026-12-28"), todo("Free thing", every=[1, "month"])]}
        yield fake


# ── words ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("text", "tool", "args"), [
    ("What's in Things today?", "list", {"list": "today"}), ("hey vox, what's on my to-do list", "list", {"list": "today"}),
    ("what's on my to do list tomorrow", "list", {"list": "tomorrow"}), ("show me what's coming up in Things", "list", {"list": "upcoming"}),
    ("what are my subscriptions", "list", {"project": "Subscriptions"}), ("how much do my subscriptions cost", "list", {"project": "Subscriptions"}),
    ("show my shopping list in Things", "list", {"project": "Shopping"}), ("find passport in Things", "find", {"query": "passport"}),
    ("add buy milk to Things", "add", {}), ("remind me in Things at five to call Sam", "add", {})])
def test_what_belongs_to_things(text, tool, args):
    found = match(text)
    assert (found.tool, found.args) == (f"things.{tool}", args)


@pytest.mark.parametrize("text", [
    "what things do I have to do", "tell me two things about maple trees", "add these things to my calendar", "how are things today",
    "what are the best things in life", "find things to do in Toronto", "add milk to my shopping list", "what's on my calendar today",
    "remind me to pack my things tomorrow at five", "what did I say about things"])
def test_what_does_not(text):
    assert match(text) is None


@pytest.mark.parametrize(("title", "amount"), [
    ("Music - $12.42", "12.42"), ("Chat - 32.39", "32.39"), ("Loan - $1,250", "1250"), ("Car $406", "406"), ("Call Sam at 5", None),
    ("Pay $5 or $6", None), ("Flat 12", None), ("Buy 3 - 4 eggs", None)])
def test_a_price_is_read_only_where_there_is_one(title, amount):
    assert things.price(title) == (Decimal(amount) if amount else None)


# ── in a conversation ────────────────────────────────────────────────────────


async def test_the_lists_are_read_out_and_shown(running, mac):
    _app, http = running
    answer = await turn(http, "What's in Things today?")
    assert answer["route"] == "things" and said(answer) == "You have two to-dos in Things for today. Call Sam. Renew passport."
    (card,) = answer["cards"]
    assert [(i["title"], i["overdue"], i.get("list")) for i in card["items"]] == [("Call Sam", False, None), ("Renew passport", True, "Admin")]
    assert said(await turn(http, "What's on my to-do list tomorrow?")) == "You have nothing in Things for tomorrow."
    assert said(await turn(http, "show my Garden list in Things")) == words.STATE_LINES["no_such_list"]
    assert "Renew passport" in said(await turn(http, "find passport in Things"))


async def test_what_the_subscriptions_cost_is_a_sum_by_rule(running, mac, model):  # noqa: F811
    _app, http = running
    before = len(model.asked)
    answer = said(await turn(http, "How much do my subscriptions cost?"))
    assert answer == "By the prices in their names, that's $15 a month and $30 a year. One more has no price in the name."
    assert len(model.asked) == before


async def test_a_to_do_is_added_once_and_only_after_a_yes(running, mac):
    _app, http = running
    asked = await turn(http, "Add buy milk to Things for tomorrow")
    (card,) = asked["cards"]
    assert (card["kind"], card["tool"], card["title"]) == ("preview", "things.add", "Buy milk") and mac.added == {}
    yes = {"session": asked["sessionId"], "answers": asked["turnId"]}
    assert said(await turn(http, "yes", **yes)) == "It's added to Things."
    assert (await turn(http, "yes", **yes))["route"] == client_sessions.ROUTE_LOST
    (made,) = mac.added.values()
    assert made["title"] == "Buy milk" and len(made["on"]) == 10
    asked = await turn(http, "Add call the bank to Things")
    assert said(await turn(http, "no", session=asked["sessionId"], answers=asked["turnId"])) == "Okay, I won't add it." and len(mac.added) == 1


async def test_a_title_the_gate_refuses_is_neither_said_nor_shown(running, mac, monkeypatch):
    _app, http = running
    monkeypatch.setattr(ThingsDialog, "speakable", lambda _self, line, user_text="": "Call Sam" not in line)
    assert "Call Sam" not in str(await turn(http, "What's in Things today?"))


# ── the line ─────────────────────────────────────────────────────────────────


async def test_without_the_mac_it_says_so_and_the_page_says_what_to_do(running):
    _app, http = running
    assert said(await turn(http, "What's in Things today?")) == words.AWAY_LINE
    found = (await http.get(THINGS)).json()
    assert found["state"] == "degraded" and found["guide"]["setup"]["badge"] == "Open VoxScribe" and (await http.get(f"{THINGS}/now")).json() == {"items": []}


@pytest.mark.parametrize(("state", "badge"), [("off", "Allow in Things"), ("not_installed", "Install Things"), ("too_old", "Update Things")])
async def test_what_things_itself_does_not_allow(running, state, badge):
    _app, http = running
    async with FakeMac(http, state=state) as mac:
        found = (await http.get(THINGS)).json()
        assert found["state"] == "needs_setup" and found["guide"]["setup"]["badge"] == badge
        assert [p["state"] for p in found["guide"]["parts"]][0] == "running"
        assert said(await turn(http, "Add milk to Things")) == words.STATE_LINES[state] and mac.asked == []


async def test_the_page_shows_the_real_lists_and_a_check_tells_only_a_count(running, mac):
    app, http = running
    assert (await http.get(THINGS)).json()["state"] == "ready"
    today, coming = (await http.get(f"{THINGS}/now")).json()["items"]
    assert today["card"]["items"][0]["title"] == "Call Sam" and coming["card"]["items"] == []
    done = await http.post(f"{THINGS}/check")
    assert done.json()["parts"][0]["sample"] == "2 for today" and "Sam" not in done.text
    assert "Call Sam" not in str(await rows(app, "SELECT row_to_json(t)::text FROM tool_calls t"))


@pytest.mark.parametrize("answer", [
    {"ok": True, "result": "text"}, {"ok": True, "result": {"items": [{"title": 5}], "more": False}}, {"ok": True, "result": {"items": [], "more": "no"}},
    {"ok": True, "result": {"items": [{"title": "x", "every": [0, "month"]}], "more": False}}])
async def test_an_answer_of_another_shape_is_no_answer(running, mac, answer):
    _app, http = running
    mac.answer = lambda _request: answer
    assert said(await turn(http, "What's in Things today?")) == "I couldn't read Things just now."


async def test_a_write_whose_answer_is_lost_is_not_claimed_and_not_repeated(running, mac, monkeypatch):
    app, http = running
    asked = await turn(http, "Add buy milk to Things")
    mac.answer = lambda _request: {"ok": None}                                  # done, perhaps, and never told
    line = link.links_of(app)
    monkeypatch.setattr(line, "ask", lambda *a, _ask=line.ask, **k: _ask(*a, **{**k, "within_s": 0.3}))
    answer = said(await turn(http, "yes", asked["sessionId"], answers=asked["turnId"]))
    assert "added to Things" not in answer and sum(r["op"] == "add" for r in mac.asked) == 1


async def test_a_request_nobody_waits_for_any_more_is_not_sent():
    line = link.DeviceLinks()
    first = asyncio.create_task(line.poll("mac-00000001", "Mac", {"things": "ready"}, [], hold_s=0.05))
    await first
    with pytest.raises(link.LinkFailed) as late:
        await line.ask("things", "add", {}, writes=True, within_s=0.05)
    assert late.value.code == link.UNKNOWN
    assert await line.poll("mac-00000001", "Mac", {"things": "ready"}, [], hold_s=0.05) == []
    line.leave("mac-00000001")
    assert line.state("things") == (link.AWAY, None)


async def test_a_mac_that_stopped_asking_is_away():
    now = [0.0]
    line = link.DeviceLinks(now=lambda: now[0])
    await line.poll("mac-00000001", "Mac", {"things": "ready"}, [], hold_s=0.01)
    assert line.state("things") == ("ready", "Mac")
    now[0] = link.GONE_S + 1
    assert line.state("things") == (link.AWAY, None)


async def test_one_person_never_reaches_anothers_mac(tenant_engine, monkeypatch):  # noqa: F811
    http, app, as_user = tenant_engine
    monkeypatch.setattr(link.DeviceLinks.poll, "__kwdefaults__", {"hold_s": 0.2})
    ann, bob = as_user("things-ann"), as_user("things-bob")
    async with FakeMac(http, ann) as mac:
        mac.lists = {"today": [todo("Ann's secret")]}
        assert (await http.get(THINGS, headers=ann)).json()["state"] == "ready"
        assert (await http.get(THINGS, headers=bob)).json()["state"] == "degraded"
        assert (await http.get(f"{THINGS}/now", headers=bob)).json() == {"items": []} and mac.asked == []


def test_a_model_never_sees_a_title():
    from app.local.tools.apple import without_titles
    told = "You have two to-dos in Things for today. Call Sam. Renew passport."
    assert without_titles([{"role": "assistant", "content": told}])[0]["content"] == "You have two to-dos in Things for today."


def test_a_time_is_the_persons_own(monkeypatch):
    from zoneinfo import ZoneInfo
    now = datetime(2026, 12, 28, 15, tzinfo=UTC)
    parsed = words.parse_add("add call Sam to Things tomorrow at five in the afternoon", now=now, tz=ZoneInfo("America/Toronto"))
    assert parsed.draft.title == "Call Sam" and parsed.draft.value.instant == now.replace(hour=22) + timedelta(days=1)
    assert builtin.THINGS_ADD == parsed.draft.tool


def test_that_it_was_added_is_said_only_with_the_receipt_of_adding():
    from app.local import gate
    for line in ("It's added to Things.", "I've added milk to Things."):
        assert gate.check_action_claim(line, [builtin.THINGS_ADD])[0] == "pass"
        assert gate.check_action_claim(line, [])[0] == gate.check_action_claim(line, [builtin.APPLE_CREATE_REMINDER])[0] == "replace"
