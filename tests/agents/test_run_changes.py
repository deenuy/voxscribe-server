"""A person says yes to what will happen, not to what a model says about it (VOX-AGT-006 item 2)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.local.agents import changes, prompts, toolbox
from app.local.agents.roles import agent_roles
from app.local.agents.verify import verify
from app.local.tools.registry import default_registry
from app.local.voice.reminder_store import ReminderStore
from tests.agents.run_fakes import MAIL_TOOLS

HAND = {"hand_to": "researcher", "task": "x"}
SOON = "2026-12-29T14:00:00+00:00"                      # nine in the morning in Toronto
IN_WORDS = "On Tuesday the twenty-ninth of December at nine in the morning"


@pytest.fixture
async def ready(eng):
    eng.app.state.settings.vox_timezone = "America/Toronto"
    await eng.passed("researcher")
    return eng


def _create(**args) -> dict:
    return {"tool": "reminder.create", "args": {"text": "call the lamp shop", "local_time": "2026-12-29T09:00", **args}}


async def _answer(eng, p):
    await eng.store.approve(p.id, args_digest=p.args_digest, tool_version=lambda x: x.tool_version)
    return await eng.go_on(p.run_id)


async def _reminders(eng):
    """Also one whose time has come: the clock of the engine is the real one, and the time in these tests is a fixed day."""
    return [r for r in await ReminderStore.for_voice(eng.app).list_all() if r.kind == "reminder" and r.status != "cancelled"]


async def test_the_words_of_a_time_come_from_the_instant_that_is_stored(ready):
    model = ready.model(HAND, _create())
    run = await ready.ask("remind me to call the lamp shop on Tuesday at nine")
    [p] = await ready.store.proposals()
    told = [m["content"] for m in model.prompts[1] if m["role"] == "system"][-1]
    assert told == "It is Sunday 27 December 2026, 10:00 on the person's clock (America/Toronto)."
    assert p.read_back == f"{IN_WORDS}, call the lamp shop. Shall I set it?"
    assert (p.args["when"], p.args["time_zone"], p.args["fire_at"]) == (IN_WORDS, "America/Toronto", SOON)
    run = await _answer(ready, p)
    [item] = await _reminders(ready)
    assert run.result == "Reminder set." and item.fire_at == datetime.fromisoformat(SOON)
    assert await verify(ready.app.state.store.pool, run.id) is None


@pytest.mark.parametrize("args, row", [
    ({"when": "Wednesday at noon"}, ("reminder.create", "invalid_args", "unknown_field")),     # the model's own words
    ({"time_zone": "Asia/Tokyo"}, ("reminder.create", "invalid_args", "unknown_field")),
    ({"fire_at": SOON}, ("reminder.create", "invalid_args", "unknown_field")),
    ({"local_time": "Tuesday at nine"}, ("reminder.create", "invalid_args", "pattern_mismatch")),
    ({"local_time": "2026-12-26T09:00"}, ("reminder.create", "refused", "bad_time")),
    ({"local_time": "2027-12-29T09:00"}, ("reminder.create", "refused", "bad_time")),         # the words name no year
    ({"local_time": "2026-13-45T99:00"}, ("reminder.create", "refused", "bad_time")),
    ({"local_time": "2027-03-14T02:30"}, ("reminder.create", "refused", "bad_time")),         # the clocks skip it
    ({"local_time": "2027-11-07T01:30"}, ("reminder.create", "refused", "bad_time")),         # it comes twice
])
async def test_a_time_that_cannot_be_said_truly_is_not_proposed(ready, args, row):
    ready.model(HAND, _create(**args), "I could not set it.", "I could not set it.")
    run = await ready.ask("remind me to call the lamp shop")
    assert await ready.store.proposals() == [] and await ready.tool_rows(run.id) == [row]


async def test_a_cancel_says_what_the_number_stands_for(ready):
    store = ReminderStore.for_voice(ready.app)
    keep = await store.add(kind="reminder", text="feed the cat", fire_at=datetime(2026, 12, 30, 17, 0, tzinfo=UTC),
                           time_zone="America/Toronto", created_at=ready.clock)
    ready.model(HAND, {"tool": "reminder.list", "args": {}}, {"tool": "reminder.cancel", "args": {"reminder_id": keep.id}})
    await ready.ask("cancel my reminder")
    [p] = await ready.store.proposals()
    assert "Wednesday the thirtieth of December at noon, feed the cat?" in p.read_back
    await _answer(ready, p)
    assert await _reminders(ready) == []


@pytest.mark.parametrize("args, row", [
    ({"reminder_id": "7"}, ("reminder.cancel", "refused", "unknown_item")),
    ({"reminder_id": "7", "text": "water the plants", "when": "tomorrow"}, ("reminder.cancel", "invalid_args", "unknown_field")),
])
async def test_a_cancel_of_something_that_is_not_there_is_refused(ready, args, row):
    ready.model(HAND, {"tool": "reminder.cancel", "args": args}, "There is no such reminder.", "There is no such reminder.")
    run = await ready.ask("cancel my reminder")
    assert await ready.store.proposals() == [] and await ready.tool_rows(run.id) == [row]


def test_a_model_is_not_asked_for_what_the_engine_writes():
    registry = default_registry()
    create, cancel = registry.get("reminder.create"), registry.get("reminder.cancel")
    assert set(changes.asked_args(create)["properties"]) == {"text", "local_time"}
    assert set(changes.asked_args(cancel)["properties"]) == {"reminder_id"}
    words, form = prompts.using_tools([create, cancel])
    assert "time_zone" not in words + str(form) and '"when"' not in words + str(form)


async def test_a_change_nobody_has_described_is_offered_to_no_run(eng):
    eng.tools(*MAIL_TOOLS)
    role = agent_roles(eng.app)["researcher"]
    assert "mail.trash" in [t.name for t in toolbox.role_tools(eng.app, role)]
    eng.app.state.run_changes = {}
    names = [t.name for t in toolbox.role_tools(eng.app, role)]
    assert "mail.search" in names and "mail.trash" not in names and "reminder.create" in names


async def test_the_words_stay_true_when_the_answer_comes_the_next_day(ready):
    ready.model(HAND, _create())
    await ready.ask("remind me to call the lamp shop tomorrow at nine")
    ready.forward(hours=20)
    [p] = await ready.store.proposals()
    assert "tomorrow" not in p.read_back.lower() and "twenty-ninth of December" in p.read_back
    assert ready.clock < datetime.fromisoformat(SOON) + timedelta(days=1)


