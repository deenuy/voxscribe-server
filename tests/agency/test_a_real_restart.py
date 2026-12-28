"""What the engine does by itself, shown on a real process that is killed and started again.

No app is connected and nobody talks to it: what happens here happens with every client closed. A process is ended with
SIGKILL, so nothing is saved on the way out.
"""
from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.local.agents import records as runs
from app.local.agents import state as s
from app.local.agents.saved import SavedStates
from app.local.agents.store import AgentStore
from app.local.store import Store
from app.local.voice import reminder_store as rs
from tests.agency.process import engine_process
from tests.conftest import _DB_URL

WAIT_S = 30


@pytest.fixture
async def db(throwaway_schema):
    store = await Store.create(_DB_URL, schema=throwaway_schema, enforced=False)
    yield store
    await store.close()


@pytest.fixture
def reminders(db):
    return rs.ReminderStore.for_pool(db.pool)


async def _add(reminders, **due):
    now = datetime.now(UTC)
    return await reminders.add(kind="reminder", text="stretch", fire_at=now + timedelta(**due), time_zone="UTC",
                               created_at=now)


async def _until(ask, wanted) -> float:
    import asyncio

    began = time.monotonic()
    while (found := await ask()) != wanted:
        assert time.monotonic() - began < WAIT_S, f"still {found}"
        await asyncio.sleep(0.05)
    return time.monotonic() - began


async def test_a_due_item_is_taken_with_no_client_and_nobody_asking(throwaway_schema, throwaway_data_dir, reminders):
    with engine_process(throwaway_schema, throwaway_data_dir) as engine:
        item = await _add(reminders, minutes=-1)            # due already; the engine has not been told of the row
        later = await _add(reminders, seconds=2)
        # Any change wakes it, as every way to set a reminder does. Here: one that is cancelled.
        other = await _add(reminders, hours=1)
        httpx.delete(f"{engine.url}/v1/reminders/{other.id}", timeout=20).raise_for_status()

        async def states():
            return [(await reminders.get(i.id)).status for i in (item, later)]

        await _until(states, [rs.FIRED, rs.FIRED])
        assert abs((await reminders.get(later.id)).fired_at - later.fire_at) < timedelta(seconds=2)


async def test_after_a_kill_what_came_due_is_given_once_as_missed(throwaway_schema, throwaway_data_dir, reminders):
    with engine_process(throwaway_schema, throwaway_data_dir) as engine:
        engine.kill()
    item, old = await _add(reminders, minutes=-5), await _add(reminders, hours=-13)
    half = await _add(reminders, minutes=-6)
    assert [i.id for i in await reminders.claim_due(half.fire_at + timedelta(seconds=1))][-1] == half.id  # it died here

    began = time.monotonic()
    with engine_process(throwaway_schema, throwaway_data_dir):
        async def found():
            rows = [await reminders.get(i.id) for i in (item, half)]
            return [(r.status, r.missed, r.fired_at is not None) for r in rows]

        await _until(found, [(rs.MISSED, True, True)] * 2)
        assert time.monotonic() - began < 120               # the golden record: recovered within two minutes
        first = [(await reminders.get(i.id)).fired_at for i in (item, half)]
    # Thirteen hours late is past the window: listed, and given to nobody.
    assert ((await reminders.get(old.id)).status, (await reminders.get(old.id)).fired_at) == (rs.MISSED, None)
    with engine_process(throwaway_schema, throwaway_data_dir) as again:
        assert httpx.get(f"{again.url}/v1/reminders", timeout=20).status_code == 200
        assert [(await reminders.get(i.id)).fired_at for i in (item, half)] == first        # not a second time


async def test_a_run_that_was_under_way_is_finished_by_the_next_process(throwaway_schema, throwaway_data_dir, db):
    """The rows a killed engine leaves: a run that is running, with its last saved step."""
    pytest.importorskip("langgraph")
    store, now = AgentStore(db.pool), datetime.now(UTC)
    await store.set_enabled(True)
    await store.create_run("what is 18 percent of 240, then split it 3 ways", origin_kind="typed")
    run = await store.claim_next()
    await SavedStates(db.pool, lambda: now).save(run.id, s.RunState(
        next="coordinator", agent="coordinator", task=run.request, since=now.isoformat()))
    began = time.monotonic()
    with engine_process(throwaway_schema, throwaway_data_dir, providers="local"):       # pretend models run nothing
        async def state():
            return (await store.run(run.id)).state

        await _until(state, runs.FINISHED)
    done = await store.run(run.id)
    assert "14.4" in done.result and time.monotonic() - began < 120
    assert runs.first_bad_seq(await store.journal(run.id)) is None
