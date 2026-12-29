"""The look ahead: what is recognised, what follows when the calendar changes, and what is kept (VOX-SCH-003, VOX-JDG-002).

Real: the engine, its scheduler, routes and Postgres. The calendar and the clock are the test's. Invented people only."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.local.chief_of_staff import sources
from app.local.chief_of_staff.triage import Event
from app.local.occasions import look as look_mod
from app.local.occasions import rules
from app.local.occasions.look import LookAhead
from app.local.voice.due_scheduler import DueScheduler

SECRET = "Interview with Ottoline Marsh"
ENTRY = "entry-of-the-calendar"      # no part of it can stand by chance in a random id, as "e1" could


class Hands:
    def __init__(self, clock) -> None:
        self.now = clock


@pytest.fixture
def scheduler(app, clock):
    return DueScheduler(app, clock=Hands(clock))


@pytest.fixture
def calendar(app):
    """The entries of the calendar, changed by the test: a list, or None for one that cannot be read."""
    held = {"items": [], "asked": 0, "wait": None}

    async def read(_app, _window):
        held["asked"] += 1
        if held["wait"] is not None:
            await held["wait"].wait()
        if held["items"] is None:
            raise ConnectionError
        return sources.Reading(sources.OK, tuple(held["items"]))

    app.state.brief_sources[sources.CALENDAR] = read
    return held


def entry(clock, title=SECRET, *, id="e1", hours=0.0, minutes=0, **kw) -> Event:
    start = clock() + timedelta(hours=hours, minutes=minutes)
    return Event(id, title, start, start + timedelta(hours=1), **kw)


async def listed(client) -> dict:
    return (await client.get("/v1/occasions")).json()


async def rows(app, sql: str) -> list[tuple]:
    async with app.state.store.pool.connection() as conn:
        return await (await conn.execute(sql)).fetchall()


# ── what an interview is ─────────────────────────────────────────────────────


@pytest.mark.parametrize("title, sure", [
    ("Interview, Marsh Mill", "certain"), ("Phone screen with Marsh Mill", "certain"), ("Screening  call", "certain"),
    ("Chat with the hiring manager", "certain"), ("FINAL ROUND", "certain"), ("Interviews: panel day", "maybe"),
    ("Interview candidates for the mill", "maybe"), ("Interview debrief", "maybe"), ("Panel for the mill interview", "maybe"),
    ("Onsite at the mill", "maybe"), ("Mock interview", "maybe"), ("Interviewer training", "maybe"),
    ("Dentist", None), ("Lunch with Ottoline", None), ("Reviewing the interim plan", None), ("Debrief of the sprint", None), ("", None),
])
def test_an_interview_is_recognised_by_its_words(title, sure):
    v = rules.judge(title, "Home", said=None)
    assert (v.sure if v.kind == rules.INTERVIEW else None) == sure


def test_the_persons_word_comes_before_the_calendar_and_that_before_the_title():
    assert rules.judge("Dentist", "Job hunt", said=None, calendars=("job hunt",)).rule == rules.BY_CALENDAR
    assert rules.judge("Interview", "Job hunt", said=False, calendars=("job hunt",)).kind == rules.APPOINTMENT
    assert rules.judge("Call with Sam", "Home", said=True) == rules.Verdict(rules.INTERVIEW, rules.CERTAIN, rules.BY_PERSON)


# ── looking ──────────────────────────────────────────────────────────────────


async def test_the_calendar_is_read_every_five_minutes_and_not_more_often(scheduler, calendar, clock):
    for _ in range(4):
        await scheduler.next_due()
        clock.forward(minutes=1)
    assert calendar["asked"] == 1
    clock.forward(minutes=1)
    await scheduler.next_due()
    assert calendar["asked"] == 2


async def test_an_entry_made_on_the_phone_appears_and_a_moved_and_a_deleted_one_follow(client, scheduler, calendar, clock):
    assert (await listed(client))["items"] == []
    calendar["items"] = [entry(clock, hours=3)]
    clock.forward(minutes=5)
    assert await scheduler.next_due() == calendar["items"][0].start - timedelta(hours=1)
    [seen] = (await listed(client))["items"]
    assert (seen["kind"], seen["sure"], seen["state"], seen["title"]) == ("interview", "certain", "found", SECRET)
    calendar["items"] = [entry(clock, hours=5)]                 # moved
    clock.forward(minutes=5)
    assert await scheduler.next_due() == calendar["items"][0].start - timedelta(hours=1)
    [moved] = (await listed(client))["items"]
    assert moved["id"] == seen["id"] and moved["startsAt"] != seen["startsAt"]
    calendar["items"] = []                                      # deleted, cancelled or declined: the helper leaves it out
    clock.forward(minutes=5)
    assert await scheduler.next_due() is None and (await listed(client))["items"] == []


async def test_an_entry_that_is_gone_and_comes_back_is_there_again(client, calendar, clock):
    kept = calendar["items"] = [entry(clock, hours=3)]
    first = (await listed(client))["items"]
    calendar["items"] = []
    clock.forward(minutes=5)
    assert (await listed(client))["items"] == []
    calendar["items"] = kept
    clock.forward(minutes=5)
    assert (await listed(client))["items"] == first


async def test_a_calendar_that_cannot_be_read_changes_nothing_and_is_said(client, app, calendar, clock):
    calendar["items"] = [entry(clock, hours=3)]
    before = (await listed(client))["items"]
    calendar["items"] = None
    clock.forward(minutes=5)
    now = await listed(client)
    assert now["items"] == before and now["calendar"] == "failed" and now["lookedAt"] is not None


async def test_one_that_cannot_be_read_for_a_day_is_told_once_in_the_brief(app, client, calendar, clock):
    from app.local.chief_of_staff import watch

    await listed(client)
    calendar["items"] = None
    clock.forward(hours=27)
    await listed(client)
    [problem] = await watch.untold(app)
    assert problem.text == "The look ahead in your calendar has not run for a day."
    await watch.told(app, [problem])
    assert await watch.untold(app) == []


async def test_a_slow_calendar_keeps_no_reminder_waiting(scheduler, calendar, clock, monkeypatch):
    monkeypatch.setattr(look_mod, "WAIT_S", 0.01)
    calendar["wait"], calendar["items"] = asyncio.Event(), [entry(clock, hours=3)]
    began = asyncio.get_running_loop().time()
    assert await scheduler.next_due() is None and asyncio.get_running_loop().time() - began < 1
    calendar["wait"].set()
    await LookAhead.of(scheduler._app)._seen[None].running
    assert await scheduler.next_due() is not None and calendar["asked"] == 1


async def test_all_day_entries_begun_ones_and_the_second_of_two_calendars_are_left_out(client, calendar, clock):
    calendar["items"] = [entry(clock, hours=-1), entry(clock, id="day", hours=2, all_day=True), entry(clock, id="a", hours=3),
                         entry(clock, id="b", hours=3)]
    assert len((await listed(client))["items"]) == 1


async def test_a_repeating_entry_is_one_occasion_for_each_time(client, calendar, clock):
    calendar["items"] = [entry(clock, hours=1.5), entry(clock, hours=25)]
    assert len((await listed(client))["items"]) == 2


# ── the clocks ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("zone, start, told", [
    # Toronto, 8 March 2026: two o'clock is three. An hour before half past three is half past one.
    ("America/Toronto", datetime(2026, 3, 8, 7, 30, tzinfo=UTC), "01:30"),
    # Toronto, 1 November 2026: one o'clock comes twice. An hour before the second half past one is the first.
    ("America/Toronto", datetime(2026, 11, 1, 6, 30, tzinfo=UTC), "01:30"),
    ("Asia/Kolkata", datetime(2026, 11, 1, 6, 30, tzinfo=UTC), "11:00"),
])
async def test_the_clocks_change_that_night(client, calendar, clock, zone, start, told):
    clock.now = start - timedelta(hours=9)
    calendar["items"] = [Event("e1", "Interview", start.astimezone(ZoneInfo(zone)), start + timedelta(hours=1))]
    [seen] = (await listed(client))["items"]
    at = datetime.fromisoformat(seen["tellAt"])
    assert start - at == timedelta(hours=1) and at.astimezone(ZoneInfo(zone)).strftime("%H:%M") == told


# ── the person's word ────────────────────────────────────────────────────────


async def test_not_an_interview_holds_for_the_series_and_can_be_taken_back(client, app, calendar, clock, scheduler):
    calendar["items"] = [entry(clock, hours=3)]
    [seen] = (await listed(client))["items"]
    said = (await client.post(f"/v1/occasions/{seen['id']}/answer", json={"answer": "not_interview"})).json()
    assert (said["kind"], said["state"], said["tellAt"]) == ("appointment", "closed", None)
    assert await scheduler.next_due() is None
    calendar["items"] = [entry(clock, hours=3), entry(clock, id="e1/RID=9", hours=20)]     # another time of the same series
    clock.forward(minutes=5)
    assert [x["state"] for x in (await listed(client))["items"]] == ["closed"]
    back = (await client.post(f"/v1/occasions/{seen['id']}/answer", json={"answer": "interview"})).json()
    assert (back["kind"], back["sure"], back["state"]) == ("interview", "certain", "found") and back["tellAt"]


async def test_dont_tell_me(client, calendar, clock, scheduler):
    calendar["items"] = [entry(clock, hours=3)]
    [seen] = (await listed(client))["items"]
    said = (await client.post(f"/v1/occasions/{seen['id']}/answer", json={"answer": "dont_tell"})).json()
    assert said["tellAt"] is None and await scheduler.next_due() is None
    assert (await client.post(f"/v1/occasions/{seen['id']}/answer", json={"answer": "tell"})).json()["tellAt"]


async def test_maybe_is_asked_and_the_answer_makes_it_certain(client, calendar, clock):
    calendar["items"] = [entry(clock, "Onsite at the mill", hours=3)]
    [seen] = (await listed(client))["items"]
    assert (seen["sure"], seen["state"]) == ("maybe", "asked") and seen["tellAt"]      # told by its title, if nobody answers
    said = (await client.post(f"/v1/occasions/{seen['id']}/answer", json={"answer": "interview"})).json()
    assert (said["sure"], said["state"]) == ("certain", "found")


async def test_how_long_before_and_what_else_is_the_persons_choice(client, calendar, clock, scheduler):
    calendar["items"] = [entry(clock, hours=3), entry(clock, "Dentist", id="d", hours=4)]
    assert len((await listed(client))["items"]) == 1            # other appointments are off, and nothing of them is kept
    got = await client.put("/v1/occasions/settings", json={"interviewMinutes": 120, "appointmentMinutes": 30})
    assert got.json()["interviewMinutes"] == 120 and "interview" in got.json()["words"]
    assert await scheduler.next_due() == calendar["items"][0].start - timedelta(hours=2)
    assert [x["kind"] for x in (await listed(client))["items"]] == ["interview", "appointment"]
    await client.put("/v1/occasions/settings", json={"interviewMinutes": None})
    asked = calendar["asked"]
    clock.forward(minutes=10)
    assert await scheduler.next_due() is None and calendar["asked"] == asked       # off: nobody looks
    assert (await client.put("/v1/occasions/settings", json={"interviewMinutes": 45})).status_code == 400


# ── what stays private ───────────────────────────────────────────────────────


async def test_the_title_is_not_stored_logged_or_sent_in_an_event(app, client, calendar, clock, heard, caplog):
    with caplog.at_level(logging.DEBUG):
        calendar["items"] = [entry(clock, id=ENTRY, hours=3)]
        [seen] = (await listed(client))["items"]
        await client.post(f"/v1/occasions/{seen['id']}/answer", json={"answer": "dont_tell"})
    assert SECRET not in caplog.text and SECRET not in json.dumps(heard, default=str)
    assert ("occasion.changed", {"occasionId": seen["id"], "state": "found"}) in heard
    for table in ("occasions", "occasion_answers", "tool_calls", "notifications"):
        assert SECRET not in str(await rows(app, f"SELECT * FROM {table}")) and ENTRY not in str(await rows(app, f"SELECT * FROM {table}"))


async def test_a_title_the_gate_refuses_is_not_shown(client, calendar, clock, monkeypatch):
    from app.local.routers import occasions

    monkeypatch.setattr(occasions, "passes", lambda _app, _line: False)
    calendar["items"] = [entry(clock, hours=3)]
    assert [x["title"] for x in (await listed(client))["items"]] == [None]


async def test_erase_takes_it_and_the_titles_in_memory(app, client, calendar, clock):
    calendar["items"] = [entry(clock, hours=3)]
    await listed(client)
    assert (await client.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    assert await rows(app, "SELECT 1 FROM occasions") == [] and LookAhead.of(app).seen.titles == {}


async def test_the_other_products_do_not_look(app, client, calendar, scheduler, monkeypatch):
    monkeypatch.setattr(look_mod, "product_mode", lambda _app: "senior_care")
    assert await scheduler.next_due() is None and calendar["asked"] == 0


async def test_one_person_never_sees_the_calendar_of_another(tenant_engine):
    client, app, as_user = tenant_engine
    ada, ben = as_user("ada-uuid"), as_user("ben-uuid")
    from app.local import tenancy

    async def read(_app, window):
        mine = tenancy.current_tenant() == tenancy.tenant_key("ada-uuid")
        start = datetime.now(UTC) + timedelta(hours=3)
        return sources.Reading(sources.OK, (Event("e1", SECRET, start, start + timedelta(hours=1)),) if mine else ())

    app.state.brief_sources = {sources.CALENDAR: read}
    [seen] = (await client.get("/v1/occasions", headers=ada)).json()["items"]
    assert (await client.get("/v1/occasions", headers=ben)).json()["items"] == []
    got = await client.post(f"/v1/occasions/{seen['id']}/answer", headers=ben, json={"answer": "dont_tell"})
    assert got.status_code == 404
