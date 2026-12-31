"""The board over the real tables: each row and count is what the tables say, each action is the one its source has, and what is over stops.
Invented work only."""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.local.ask.routines import service as routines
from app.local.ask.work import store as works
from app.local.responsibilities import store as watches
from app.local.staff import board, chief, handed, person, say
from app.local.staff import states as st
from app.local.staff.store import LEASE, MOST_TRIES, Rows

PLAN = {"title": "Morning roundup", "task": "New posts for violin teachers", "searches": ["violin teacher job Lyon"], "days": [1, 2, 3, 4, 5], "at_minute": 480}


def now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
async def staffed(client):
    """The real engine with the board switched on. Nothing comes round by itself: a test asks for each look."""
    app = client._transport.app
    await app.state.due_scheduler.stop()
    app.state.settings.staff_board = True
    await chief.start(app)
    yield app, client
    chief.stop(app)


async def seen(http) -> dict:
    r = await http.get("/v1/staff/board")
    assert r.status_code == 200, r.text
    return r.json()


async def a_watch(app, **over) -> watches.Watch:
    values = {"words": "watch for a new bridge", "subject": "Marsh Mill", "role": None, "event": "other", "event_words": "a new bridge", "every_s": 600, "until_at": now() + timedelta(days=6), "now": now()}
    return (await watches.Store.for_app(app).create(**values | over))[0]


async def a_work(app, state: str, **columns) -> str:
    store, id_ = works.Store.for_app(app), str(uuid.uuid4())
    await store.add(works.Work(id_, str(uuid.uuid4()), "report", "A report on hives", "Write a report on hives", steps=[{"text": "Read", "state": "done", "ms": 1}, {"text": "Write", "state": "now", "ms": None}, {"text": "Check", "state": "next", "ms": None}]))
    values = {"state": state, **({"started_at": now()} if state != "waiting" else {}), **({"ended_at": now()} if state in ("asking", "done") else {}), **columns}
    await store._all(f"UPDATE works SET {', '.join(f'{k} = %({k})s' for k in values)} WHERE id = %(id)s", values | {"id": id_})
    return id_


async def test_with_the_switch_off_there_is_no_board(client):
    assert (await client.get("/v1/staff/board")).status_code == 404
    assert not hasattr(client._transport.app.state, "staff_chief")


async def test_vox_is_there_once_and_always_on(staffed):
    app, http = staffed
    for _ in range(2):
        await app.state.staff_chief.look()
    rows = await Rows.for_app(app)._all("SELECT id, type, state, expires_at FROM assignments")
    assert rows == [{"id": "vox:chief", "type": "always_on", "state": "watching", "expires_at": None}]
    b = await seen(http)
    assert (b["chief"]["name"], b["chief"]["title"], b["chief"]["summary"]) == ("Vox", "Chief of AI Staff", "All quiet")
    assert len(b["staff"]) == 7 and {x["state"] for x in b["staff"]} == {"available"} and b["counts"] == {"working": 0, "needs_you": 0, "active": 0} and b["missing"] == []
    for action in ("cancel", "pause", "extend", "run_now"):
        assert (await http.post(f"/v1/assignments/vox:chief/{action}")).status_code == 409, action


async def test_each_row_and_count_is_what_the_tables_say(staffed):
    app, http = staffed
    r, _ = await routines.begin(app, PLAN, str(uuid.uuid4()))
    w = await a_watch(app)
    runs, asks = await a_work(app, "running"), await a_work(app, "asking")
    b = await seen(http)
    mine = {a["id"]: a for a in b["chief"]["assignments"]}
    assert {i: (a["type"], a["state"]) for i, a in mine.items()} == {
        f"routine:{r.id}": ("scheduled", "sleeping"), f"watch:{w.id}": ("watch", "watching"), f"work:{runs}": ("mission", "working"), f"work:{asks}": ("mission", "needs_you")}
    assert b["counts"] == {"working": 1, "needs_you": 1, "active": 4} and b["chief"]["summary"] == "1 working, 1 needs you"
    assert (mine[f"work:{runs}"]["step"], mine[f"work:{runs}"]["steps"]) == (2, 3) and mine[f"routine:{r.id}"]["step"] is None
    assert [a["id"] for a in b["needs_you"]] == [f"work:{asks}"] == [b["chief"]["assignments"][0]["id"]]
    assert datetime.fromisoformat(mine[f"routine:{r.id}"]["next_at"]) == r.next_at and mine[f"watch:{w.id}"]["expires_at"]

    told = " ".join(await say.told(app, "Vox, what is my team working on?"))
    assert "step two of three" in told and "One thing needs you." in told and "Two things are on watch or scheduled." in told and "Morning roundup, next" in told and "All seven agents are free." in told


async def test_two_of_one_name_are_told_as_two(staffed):
    app, _http = staffed
    for _ in range(2):
        await a_work(app, "asking")
    told = await say.told(app, "What is my team working on?")
    assert "Two things need you." in told and "A report on hives waits for your choice, and so does another one of that name." in told


async def test_a_routine_works_and_goes_back_to_sleep(staffed):
    app, http = staffed
    r, _ = await routines.begin(app, PLAN, str(uuid.uuid4()))
    await routines.s.Store.for_app(app).set(r.id, now(), kind="research")
    ends = asyncio.Event()
    routines._start(app, (None, r.id, 1), ends.wait())
    assert (await seen(http))["counts"]["working"] == 1
    ends.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert (await seen(http))["chief"]["assignments"][0]["state"] == "sleeping"


async def test_pause_resume_cancel_and_the_history_of_a_routine(staffed):
    app, http = staffed
    r, _ = await routines.begin(app, PLAN, str(uuid.uuid4()))
    store = routines.s.Store.for_app(app)
    for number, outcome in ((1, "new"), (2, "failed")):
        await store.begin(r.id, number, now(), now())
        await store.end(r.id, number, now(), outcome, shown=3 if outcome == "new" else 0)
    at = f"/v1/assignments/routine:{r.id}"
    d = (await http.get(at)).json()
    assert [(x["id"], x["outcome"]) for x in d["runs"]] == [("2", "failed"), ("1", "ok")]
    assert [x["run"] for x in d["timeline"] if x["kind"] == "ended"] == ["2", "1"] and d["assignment"]["state"] == "sleeping" and d["assignment"]["trouble"]
    for action, state in (("pause", "paused"), ("pause", "paused"), ("resume", "sleeping")):
        assert (await http.post(f"{at}/{action}")).json()["assignment"]["state"] == state
    assert (await http.post(f"{at}/resume")).status_code == 409 and (await http.post(f"{at}/extend")).status_code == 409
    assert (await http.post(f"{at}/cancel")).json() == {"assignment": None}
    b = await seen(http)
    assert await store.get(r.id) is None and b["counts"]["active"] == 0 and [(a["title"], a["state"]) for a in b["recently_closed"]] == [("Morning roundup", "cancelled")]
    assert (await http.post(f"{at}/pause")).status_code == 409


async def test_a_watch_has_an_end_can_be_given_more_time_and_closes_at_its_deadline(staffed):
    app, http = staffed
    old = await a_watch(app, until_at=None)
    assert await person.Watches(app).tend(now()) == 1
    until = (await watches.Store.for_app(app).get(old.id)).until_at
    assert timedelta(days=29) < until - now() <= timedelta(days=30)
    longer = (await http.post(f"/v1/assignments/watch:{old.id}/extend", json={"days": 7})).json()["assignment"]["expires_at"]
    assert datetime.fromisoformat(longer) == until + timedelta(days=7)
    assert (await http.post(f"/v1/assignments/watch:{old.id}/extend", json={"until": (now() - timedelta(days=1)).isoformat()})).status_code == 400

    over = await a_watch(app, subject="Combly", until_at=now() - timedelta(seconds=1))
    await watches.Store.for_app(app).move(over.id, watches.PAUSED, watches.PERSON, now())        # nobody looks after a paused one
    assert await app.state.staff_chief.look() >= 1
    closed = (await seen(http))["recently_closed"]
    assert [(a["id"], a["state"]) for a in closed] == [(f"watch:{over.id}", "expired")]


async def test_long_work_past_its_end_stops_and_says_expired(staffed):
    app, http = staffed
    id_, asks = await a_work(app, "waiting"), await a_work(app, "asking", ended_at=now() - timedelta(days=15))
    rows = Rows.for_app(app)
    [a] = [x for x in await handed.LongWork(app).assignments(now()) if x.source_id == id_]
    await rows.lengthen(a, now() - timedelta(seconds=1), now())
    await app.state.staff_chief.look()
    store = works.Store.for_app(app)
    assert ((await store.get(id_)).state, (await store.get(asks)).state) == ("stopped", "done")
    assert {(x["id"], x["state"]) for x in (await seen(http))["recently_closed"]} >= {(f"work:{id_}", "expired")}
    assert (await rows.events(f"work:{id_}"))[0].note == "its_time_is_over"


async def test_a_choice_that_was_given_more_time_is_not_let_go(staffed):
    app, http = staffed
    asks = await a_work(app, "asking", ended_at=now() - timedelta(days=13))
    assert (await http.post(f"/v1/assignments/work:{asks}/extend", json={"days": 10})).status_code == 200
    await works.Store.for_app(app).let_go(timedelta(days=12))
    assert (await works.Store.for_app(app).get(asks)).state == "asking"
    assert (await http.post(f"/v1/assignments/work:{asks}/cancel")).json()["assignment"]["state"] == "cancelled"
    assert (await works.Store.for_app(app).get(asks)).state == "done"           # its pages stay


async def test_a_run_that_says_nothing_is_tried_again_and_then_has_failed(staffed):
    app, _http = staffed
    rows, at = Rows.for_app(app), now()
    a = st.Assignment("test", "1", st.ONE_OFF, "Count the hives", st.QUEUED)
    assert await rows.adopt(a, at) and not await rows.adopt(a, at)
    run = await rows.begin_run(a.id, at)
    assert run and await rows.begin_run(a.id, at) is None and (await rows.get(a.id)).state == st.WORKING
    for n in range(1, MOST_TRIES + 1):
        assert await rows.lapse(at) == 0
        at += LEASE + timedelta(seconds=1)
        assert await rows.lapse(at) == 1
        assert (await rows.get(a.id)).state == (st.RETRYING if n < MOST_TRIES else st.FAILED)
        if n < MOST_TRIES:
            assert await rows.begin_run(a.id, at) == run
    assert not await rows.beat(run, at)
    assert [(e.from_state, e.to_state) for e in await rows.events(a.id)][0] == (st.WORKING, st.FAILED)


async def test_what_is_cancelled_takes_its_run_with_it_and_a_refused_change_leaves_nothing(staffed):
    app, _http = staffed
    rows, at = Rows.for_app(app), now()
    a = st.Assignment("test", "2", st.SCHEDULED, "Count the hives", st.SLEEPING)
    await rows.adopt(a, at)
    run = await rows.begin_run(a.id, at)
    before = len(await rows.events(a.id))
    with pytest.raises(st.NotAllowed):
        await rows.move(a.id, st.COMPLETED, at)
    assert len(await rows.events(a.id)) == before and (await rows.get(a.id)).state == st.WORKING
    assert await rows.move(a.id, st.CANCELLED, at) and not await rows.move(a.id, st.CANCELLED, at)
    assert not await rows.beat(run, at) and not await rows.end_run(run, at)


async def test_a_source_that_fails_costs_its_own_rows(staffed, monkeypatch):
    app, http = staffed
    await a_watch(app)

    async def broken(_self, _since):
        raise ConnectionError
    monkeypatch.setattr(person.Routines, "assignments", broken)
    b = await seen(http)
    assert b["missing"] == ["routine"] and b["counts"]["active"] == 1 and b["chief"]["health"] in (board.DEGRADED, board.OFFLINE)


async def test_a_change_of_a_source_is_told_to_the_screens(staffed, monkeypatch):
    app, _http = staffed
    told = []
    monkeypatch.setattr(chief, "SETTLE_S", 0)
    monkeypatch.setattr(chief, "_tell", lambda: told.append(1))
    for _ in range(3):
        routines._tell(str(uuid.uuid4()), "active")
    await asyncio.sleep(0.05)
    assert told == [1]                          # three events, one word to the screens
