"""The interview on a real engine process that is killed at each step and started again (scenario-interview.md,
`test_a_kill_at_every_step_tells_it_at_most_once_and_never_forgets_it`).

Real: the engine as a program, Postgres, the calendar helper's protocol over a socket, and the voice client's own link to
the engine. Pretend: the helper's entries, and the Mac that would speak. The clock is the machine's, so the entry is made
to come due a few seconds after the start.
"""
from __future__ import annotations

import asyncio
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.local.store import Store
from app.local.voice_client.link import EngineAddress, EngineLink
from tests.agency.process import engine_process
from tests.conftest import _DB_URL
from tests.voice.unit.apple_fakes import FakeHelper, event

WAIT_S = 30
SAID = "you have an interview in one hour. Are you prepared?"
AWAKE = {"VOXSCRIBE_QUIET_HOURS_ENABLED": "true", "VOXSCRIBE_QUIET_HOURS_START": "00:00", "VOXSCRIBE_QUIET_HOURS_END": "00:00"}


@pytest.fixture
async def helper():
    """A calendar helper in a home of the test's. A socket's path is short, so the home is in /tmp."""
    home = Path(tempfile.mkdtemp(prefix="vxk", dir="/tmp"))
    fake = FakeHelper()
    shutil.rmtree(fake.folder)
    fake.folder = home / "Library" / "Application Support" / "VoxScribe Calendar Helper"
    fake.folder.mkdir(parents=True, mode=0o700)
    await fake.start()
    fake.home = home
    yield fake
    await fake.stop()
    shutil.rmtree(home, ignore_errors=True)


@pytest.fixture
async def db(throwaway_schema):
    store = await Store.create(_DB_URL, schema=throwaway_schema, enforced=False)
    yield store
    await store.close()


async def rows(db, sql: str) -> list[tuple]:
    async with db.pool.connection() as conn:
        return await (await conn.execute(sql)).fetchall()


async def until(db, sql: str, wanted) -> None:
    async with asyncio.timeout(WAIT_S):
        while await rows(db, sql) != wanted:
            await asyncio.sleep(0.03)


class Mac:
    """The voice client's link, and somebody who listens. `stops_at`: what it does not do any more."""

    def __init__(self, url: str, stops_at: str | None = None) -> None:
        self.link, self.stops_at = EngineLink(EngineAddress(url, "none")), stops_at
        self.heard, self.reached = [], asyncio.Event()
        self.task = asyncio.create_task(self._listen())

    async def _listen(self) -> None:
        async for kind, data in self.link.events():
            if kind != "notification.line":
                continue
            if self.stops_at == "asked":
                self.reached.set()
                continue
            line = await self.link.notice_line(data["notificationId"])
            if line is None:
                continue
            self.heard.append(line)
            self.notice = line.notification
            if self.stops_at != "given":
                await self.link.report(line.notification, "said")
            self.reached.set()

    async def close(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        await self.link.close()


async def _settle_leases(db) -> None:
    """Two minutes later, without the two minutes."""
    async with db.pool.connection() as conn:
        await conn.execute("UPDATE notifications SET lease_until = now() - interval '1 second' WHERE state = 'taken'")
        await conn.execute("UPDATE notification_tries SET began_at = began_at - interval '3 minutes' WHERE state = 'given'")


@pytest.mark.parametrize("step", ["found", "asked", "given", "given_and_reported_later", "said"])
async def test_a_kill_at_every_step_tells_it_at_most_once_and_never_forgets_it(
        throwaway_schema, throwaway_data_dir, db, helper, step):
    start = (datetime.now(UTC) + timedelta(minutes=60, seconds=14 if step == "found" else 6)).replace(microsecond=0)
    helper.events = [event("Interview, Marsh Mill", start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                           (start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))]
    options = {"home": helper.home, "env": AWAKE}
    with engine_process(throwaway_schema, throwaway_data_dir, **options) as engine:
        mac = Mac(engine.url, {"given_and_reported_later": "given"}.get(step, step))
        if step == "found":
            await until(db, "SELECT state FROM occasions", [("found",)])
        else:
            await asyncio.wait_for(mac.reached.wait(), WAIT_S)
        engine.kill()
        await mac.close()
    heard = [str(x) for x in mac.heard]

    with engine_process(throwaway_schema, throwaway_data_dir, **options) as engine:
        after = Mac(engine.url)
        if step == "given_and_reported_later":          # the Mac lived on, and its receipt waited for the engine
            assert await after.link.report(mac.notice, "said")
        elif step == "given":                           # the Mac died with it: nobody will ever know
            await _settle_leases(db)
            await after.link._http.get("/v1/occasions", headers=after.link._headers())
        if step == "given":
            await until(db, "SELECT channel, state, reason FROM notification_tries ORDER BY began_at",
                        [("voice", "unknown", None), ("banner", "asked", "quiet_hours")])
        else:
            if step in ("asked", "found"):
                await _settle_leases(db)
            await until(db, "SELECT count(*) FROM notifications WHERE state = 'told' OR EXISTS (SELECT 1 FROM"
                            " notification_tries WHERE channel = 'banner')", [(1,)])
        await asyncio.sleep(1)                          # time to do it wrong
        heard += [str(x) for x in after.heard]
        await after.close()

    assert await rows(db, "SELECT count(*) FROM notifications") == [(1,)] and len(heard) <= 1
    aloud = [x for x in heard if x.lower().endswith(SAID.lower())]
    banners = (await rows(db, "SELECT count(*) FROM notification_tries WHERE channel = 'banner'"))[0][0]
    assert (len(aloud), banners) == {"given": (1, 1), "asked": (0, 1)}.get(step, (1, 0))
