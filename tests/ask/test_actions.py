"""Something to be done in the world, asked for in Ask (VOX-ANS-005). Nothing without a yes to exactly that, and once. Invented people, and a calendar that is none."""
from __future__ import annotations

import asyncio

import pytest

from app.local.ask import aims
from app.local.voice.reminder_store import ReminderStore
from tests.ask.conftest import Script, asked, fetch
from tests.ask.test_connected_lists import helper  # noqa: F401 - the calendar that is none


async def reminders(app) -> list:
    return await ReminderStore.for_pool(app.state.store.pool).list_scheduled("reminder")


async def the_card(app, said: str, **more) -> tuple[dict, dict]:
    result, _ = await asked(app, said, Script(), **more)
    return result, next((b for b in result["blocks"] if b["type"] == "action_card"), None)


async def decide(http, card: dict, decision: str, **changes):
    return await http.post(f"/v1/ask/actions/{card['actionId']}", json={"decision": decision} | ({"changes": changes} if changes else {}))


async def test_nothing_is_done_before_the_yes_and_then_exactly_that(running, helper):
    app, http = running
    result, card = await the_card(app, "Add a meeting with Theo to my calendar tomorrow from 2 to 3 pm")
    assert result["intent"] == aims.ACTION and helper.made == {} and card["actionType"] == "create_event" and "Nothing happens before you say yes" in result["answer"]
    assert {r["name"] for r in card["preview"]} == {"What", "When", "Where"} and card["fields"]["start"].endswith("T14:00")
    done = (await decide(http, card, "approve")).json()
    assert (done["type"], done["state"]) == ("result_card", "done") and len(helper.made) == 1
    [made] = helper.made.values()
    assert "Meeting with Theo" in str(made)
    [run] = (await http.get(f"/v1/ask/threads/{result['threadId']}")).json()["runs"]
    assert run["blocks"] == [done]                          # the outcome stands where the card was


async def test_a_yes_that_is_pressed_twice_is_done_once(running, helper):
    app, http = running
    _, card = await the_card(app, "Remind me tomorrow at 4 pm to call Mara")
    answers = await asyncio.gather(*(decide(http, card, "approve") for _ in range(5)))
    assert len(await reminders(app)) == 1 and {a.status_code for a in answers} == {200}
    assert (await decide(http, card, "approve")).json()["state"] == "done" and (await decide(http, card, "cancel")).json()["state"] == "done" and len(await reminders(app)) == 1


async def test_a_no_does_nothing_and_cannot_become_a_yes(running, helper):
    app, http = running
    _, card = await the_card(app, "Remind me tomorrow at 4 pm to call Mara")
    assert (await decide(http, card, "cancel")).json()["state"] == "cancelled" and (await decide(http, card, "approve")).json()["state"] == "cancelled"
    assert await reminders(app) == [] and [r[0] for r in await fetch(app, "SELECT status FROM tool_calls WHERE tool = 'reminder.create' ORDER BY called_at")][-1] == "declined"


async def test_what_was_changed_on_the_card_is_what_is_done(running, helper):
    app, http = running
    _, card = await the_card(app, "Remind me tomorrow at 9 to call Mara")
    assert card["fields"]["start"].endswith("T09:00")       # nine in the morning, and it can be changed
    day = card["fields"]["start"][:10]
    assert (await decide(http, card, "approve", title="Call Mara and Theo", start=f"{day}T18:30")).json()["title"].startswith("Call Mara and Theo")
    [made] = await reminders(app)
    assert made.text == "Call Mara and Theo" and made.fire_at.minute == 30


@pytest.mark.parametrize("changes", [{"title": " "}, {"title": "Call", "start": "soon"}, {"title": "Call", "start": "2020-01-01T10:00"}, {"title": "Call", "start": None}, {"title": "Call", "start": "2030-13-01T10:00"}])
async def test_a_change_that_cannot_be_done_leaves_the_card_as_it_is(running, helper, changes):
    app, http = running
    _, card = await the_card(app, "Remind me tomorrow at 4 pm to call Mara")
    assert (await decide(http, card, "approve", **changes)).status_code in (400, 422) and await reminders(app) == []
    assert (await decide(http, card, "approve")).json()["state"] == "done"


async def test_what_the_page_sends_cannot_name_another_tool(running, helper):
    app, http = running
    _, card = await the_card(app, "Remind me tomorrow at 4 pm to call Mara")
    sent = await http.post(f"/v1/ask/actions/{card['actionId']}", json={"decision": "approve", "tool": "apple.create_calendar_event", "changes": {"title": "x", "args": {}}})
    assert sent.status_code in (400, 422) and await reminders(app) == [] and helper.made == {}
    assert (await http.post(f"/v1/ask/actions/{card['actionId'][:-4]}0000", json={"decision": "approve"})).status_code == 404


async def test_an_old_yes_is_too_late(running, helper):
    app, http = running
    _, card = await the_card(app, "Remind me in 3 days at 4 pm to call Mara")
    async with app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE ask_actions SET created_at = now() - interval '25 hours'")
        await conn.commit()
    assert (await decide(http, card, "approve")).json()["state"] == "expired" and await reminders(app) == []


async def test_a_missing_time_is_asked_for_and_the_answer_goes_on(running, helper):
    app, _ = running
    first, card = await the_card(app, "Remind me to feed the bees")
    assert card is None and first["answer"].endswith("?")
    second, card = await the_card(app, "tomorrow at 4 pm", thread=first["threadId"])
    assert second["intent"] == aims.ACTION and card["fields"]["title"].casefold() == "feed the bees"


async def test_a_calendar_that_may_not_be_written_says_so_at_once(running, helper):
    app, _ = running
    helper.access = {"calendar": "denied", "reminders": "denied"}
    result, card = await the_card(app, "Add a meeting with Theo to my calendar tomorrow from 2 to 3 pm")
    assert card is None and "permission" in result["answer"] and helper.made == {}


async def test_what_is_asked_again_and_again_is_not_offered_once(running, helper):
    _, card = await the_card(running[0], "Remind me every day at 4 pm to feed the bees")
    assert card is None
