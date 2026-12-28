"""What the assistant does not do yet, each as the test that will show it.

Every test here fails today, for the reason it names, and is marked so (`strict`): the day the behaviour is there, the
mark is wrong, the suite says so, and the mark goes. No test is ever changed to make it pass.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from app.local.agents import records as runs
from app.local.agents.store import AgentStore
from app.local.chief_of_staff.schedule import BriefSchedule
from app.local.chief_of_staff.triage import Event
from app.local.memory_store import upkeep
from app.local.voice import reminder_store as rs
from app.local.voice.due_scheduler import EVENT_KIND, DueScheduler


def still_open(reason: str, raises=AssertionError):
    return pytest.mark.xfail(reason=reason, strict=True, raises=raises)


class Hands:
    """The scheduler's clock, from the app's."""

    def __init__(self, clock) -> None:
        self.now = clock


def _scheduler(app, clock) -> DueScheduler:
    from app.local.turns.due import ClientLines

    window = timedelta(hours=12)
    return DueScheduler(app, clock=Hands(clock), clients=ClientLines(app), missed_window=window,
                        also=BriefSchedule(app, missed_window=window))


@pytest.fixture
def reminders(app):
    return rs.ReminderStore.for_pool(app.state.store.pool)


async def _due_now(reminders, clock) -> rs.Item:
    return await reminders.add(kind="reminder", text="stretch", fire_at=clock(), time_zone="UTC", created_at=clock())


async def _say(client, text: str) -> dict:
    return (await client.post("/v1/voice/turns", json={"text": text})).json()


# ── told, once, and known to be told ─────────────────────────────────────────


@still_open("an item that fell due while no app was connected is written down as given, and nobody was told")
async def test_what_nobody_received_is_still_owed(app, clock, reminders):
    from app.local import events

    assert events.subscriber_count() == 0 and getattr(app.state, "voice_host", None) is None
    item, scheduler = await _due_now(reminders, clock), _scheduler(app, clock)
    await scheduler.fire_due(clock())
    await scheduler.settle()
    after = await reminders.get(item.id)
    assert after.status == rs.FIRED and after.spoken is False
    assert after.speak_owed                         # false today: no list, screen or conversation brings it up again


@still_open("the telling comes before the row that says so, so a stop in between tells it again")
async def test_a_stop_between_telling_and_writing_it_down_does_not_tell_twice(app, clock, reminders, heard, monkeypatch):
    item, before = await _due_now(reminders, clock), _scheduler(app, clock)

    async def stopped(*_a, **_k):
        raise ConnectionError

    with monkeypatch.context() as patch:
        patch.setattr(rs.ReminderStore, "mark_delivered", stopped)
        await before.fire_due(clock())
        await before.settle()
    clock.forward(minutes=1)
    after = _scheduler(app, clock)
    await after.recover(clock())
    await after.settle()
    assert [data["id"] for kind, data in heard if kind == EVENT_KIND] == [item.id]


@still_open("the day is taken before the brief is made, and nothing gives it back")
async def test_a_brief_that_a_stop_cut_off_is_made_after_the_restart(client, app, clock):
    clock.forward(hours=-1)
    (await client.put("/v1/chief-of-staff/settings", json={"enabled": True, "time": "07:00"})).raise_for_status()
    clock.forward(hours=1)
    window = timedelta(hours=12)
    assert await BriefSchedule(app, missed_window=window).due() is not None      # taken in hand, and the engine stops
    clock.forward(minutes=5)
    assert await BriefSchedule(app, missed_window=window).due() is not None


@still_open("the nightly work looks at the hour and not at when it last ran")
async def test_nightly_work_missed_at_three_is_done_later_that_day(app, monkeypatch):
    nights = []

    class FourInTheMorning(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 28, 4, 5, tzinfo=tz)

    async def once(_app, *, night):
        nights.append(night)

    monkeypatch.setattr(upkeep, "datetime", FourInTheMorning)
    monkeypatch.setattr(upkeep, "run_once", once)
    await upkeep._round(app)                        # the first round after a night with the engine off
    assert nights == [True]


# ── a responsibility ─────────────────────────────────────────────────────────


@still_open("a standing request is answered like any other talk, and nothing is stored")
async def test_a_standing_request_is_stored_apart_from_the_conversation(client, app, monkeypatch):
    from app.local import llm_adapter

    async def talk(*_a, **_k):
        yield "Of course."

    monkeypatch.setattr(llm_adapter, "stream_reply", talk)
    await _say(client, "keep an eye on the careers page of Acme and tell me about new positions until I tell you to stop")
    kept = await client.get("/v1/responsibilities")
    assert kept.status_code == 200 and len(kept.json()["responsibilities"]) == 1


@still_open("no part of the engine starts a run by a schedule")
async def test_a_schedule_starts_a_run_with_nobody_there(app, clock, client):
    await AgentStore.for_app(app).set_enabled(True)
    made = await client.post("/v1/responsibilities", json={
        "kind": "recurring", "request": "look for new books on bridges", "every": "day", "at": "08:00"})
    assert made.status_code == 201
    scheduler = _scheduler(app, clock)
    clock.forward(days=1)
    await scheduler.fire_due(clock())
    await scheduler.settle()
    assert [r.origin_kind for r in await AgentStore.for_app(app).runs()] == ["schedule"]


@still_open("the calendar is read when it is asked about, and never looked at ahead of time")
async def test_an_interview_in_an_hour_is_brought_up_by_itself(app, clock, connect):
    connect(calendar=[Event("e1", "Interview with Acme", clock() + timedelta(hours=2), clock() + timedelta(hours=3))])
    assert await _scheduler(app, clock).next_due() == clock() + timedelta(hours=1)


@still_open("asked what it did, the reply model answers from nothing")
async def test_what_have_you_been_doing_for_me_is_answered_from_the_records(client, monkeypatch):
    from app.local import llm_adapter

    async def talk(*_a, **_k):
        yield "Nothing much."

    monkeypatch.setattr(llm_adapter, "stream_reply", talk)
    assert (await _say(client, "what have you been doing for me while I was away"))["route"] != "llm"


# ── agents ───────────────────────────────────────────────────────────────────


@still_open("a run's findings end with the run: nothing in the product keeps one")
async def test_a_finding_of_a_run_is_offered_to_shared_memory_with_its_author(eng):
    eng.model({"hand_to": "writer", "task": "write about lamps"}, "Brass lamps are quiet.", "Brass lamps are quiet.")
    run = await eng.ask("write a line about brass lamps")
    assert run.state == runs.FINISHED
    assert await eng.rows("SELECT written_by FROM memory_items WHERE source_ref = %s", run.id) != []


@still_open("the queue holds three", raises=runs.NotAllowed)
async def test_twenty_tasks_at_once_are_all_taken(app):
    store = AgentStore.for_app(app)
    await store.set_enabled(True)
    await asyncio.gather(*(store.create_run(f"task {n}", origin_kind="typed") for n in range(20)))
