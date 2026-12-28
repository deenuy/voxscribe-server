"""A question to the calendar over POST /v1/voice/turns, as the page and as the voice client ask it (VOX-TLS-011, VOX-RPL-014).
Real: the application, its sessions, router, tool runtime, gate and records. The helper and the reply model are made up."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.local.context import device_zone, zone
from app.local.turns import client_sessions
from app.local.turns.text_reply import Sentence
from tests.test_client_turns import model, rows, running, said, say  # noqa: F401 - fixtures
from tests.voice.unit.apple_fakes import FakeHelper, event

ASK = "Remind me on my upcoming appointments for next week."


@pytest.fixture
async def calendar(running):  # noqa: F811
    app, http = running
    helper = await FakeHelper().start()
    app.state.apple_helper_dir = helper.folder
    here = datetime.now(zone(device_zone(app.state.settings))).replace(hour=10, minute=0, second=0, microsecond=0)
    monday = here - timedelta(days=here.weekday()) + timedelta(days=7)
    helper.events = [event(f"Entry {i}", (monday + timedelta(days=i)).isoformat(), (monday + timedelta(days=i, hours=1)).isoformat(), id=str(i)) for i in range(6)]
    yield app, http, helper
    await helper.close()


async def test_the_page_gets_all_of_it_and_the_voice_a_summary_of_the_same(calendar, model):  # noqa: F811
    app, http, helper = calendar
    page, voice = await say(http, ASK, screen=True), await say(http, ASK)
    (card,) = page["cards"]
    assert [i["title"] for i in card["items"]] == [f"Entry {i}" for i in range(6)] and "?" not in said(page)
    assert [s["text"] for s in voice["sentences"]][0] == page["sentences"][0]["text"] == "You have six events next week."
    assert len(voice["sentences"]) == 3 and "Entry 0." in said(voice) and said(voice).endswith("Shall I go through the rest?")
    rest = await say(http, "yes", voice["sessionId"])
    assert rest["route"] == voice["route"] == page["route"] == "apple" and rest["sessionId"] == voice["sessionId"]
    assert [i for i in range(6) if f"Entry {i}." in said(rest)] == [1, 2, 3, 4, 5]
    assert model.asked == [] and set(helper.ops) == {"events"} and helper.made == {}
    assert await rows(app, "SELECT count(*) FROM reminders") == [(0,)]


async def test_a_question_sent_twice_is_run_once(calendar):
    _app, http, helper = calendar
    turn = "11111111-2222-4333-8444-555555555555"
    first = await say(http, ASK, turnId=turn)
    again = await say(http, ASK, first["sessionId"], turnId=turn)
    assert said(again) == said(first) and helper.ops["events"] == 1


async def test_nothing_is_told_between_the_offer_and_its_answer(calendar, monkeypatch):
    """What came due while nobody listened follows the first reply. After a question the voice client would take it for the end
    of the reply, and a one-word yes for a noise."""
    _app, http, _helper = calendar

    async def owed(*_a, **_kw):
        yield Sentence("While you were away, one thing came due.", "pass", "ok")

    monkeypatch.setattr(client_sessions, "owed_lines", owed)
    first = await say(http, ASK)
    assert said(first).endswith("Shall I go through the rest?")
    rest = await say(http, "yes", first["sessionId"])
    assert said(rest).startswith("Here's the rest of your calendar.") and said(rest).endswith("one thing came due.")
