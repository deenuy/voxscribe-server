"""The acceptance scene on the real engine: a clock and a calendar of the test's own, and a Mac that answers as it is told.

`Scene.run()` moves the clock from one due moment to the next, as the scheduler would, so no test waits. The Mac hears the
engine's events, says whether it may speak, fetches the line and reports what became of it. Invented people only."""
from __future__ import annotations

from datetime import datetime, timedelta

from app.local.chief_of_staff import sources
from app.local.chief_of_staff.triage import Event
from app.local.voice.due_scheduler import DueScheduler

NAME = "Robin"
LINE = f"{NAME}, you have an interview in one hour. Are you prepared?"
STEP = timedelta(seconds=1)


class Hands:
    def __init__(self, clock) -> None:
        self.now = clock


class Mac:
    """`refuses`: the reason it does not speak, None: it may, "silence": it does not answer. `ends`: how the line ends."""

    def __init__(self, client) -> None:
        self.client = client
        self.refuses: str | None = None
        self.ends: str | None = "said"
        self.asked: list[str] = []
        self.said: list[str] = []
        self.answers: list[dict] = []
        self.before_line = None                 # called between "you may" and the fetch

    async def hear(self, notice_id: str) -> None:
        self.asked.append(notice_id)
        if self.refuses == "silence":
            return
        if self.refuses is not None:
            await self.report(notice_id, "refused", self.refuses)
            return
        if self.before_line is not None:
            self.before_line()
        got = await self.client.post(f"/v1/notifications/{notice_id}/line")
        if got.status_code != 200:
            return
        self.answers.append(got.json())
        if not got.json()["sentences"]:
            return                              # the gate let nothing through: there is nothing to play
        self.said += [x["text"] for x in got.json()["sentences"]]
        if self.ends == "said":
            await self.report(notice_id, "said")
        elif self.ends is not None:
            await self.report(notice_id, "refused", self.ends)

    async def report(self, notice_id: str, state: str, reason: str | None = None, channel: str = "voice") -> dict:
        body = {"channel": channel, "state": state} | ({"reason": reason} if reason else {})
        return (await self.client.post(f"/v1/notifications/{notice_id}/receipts", json=body)).json()

    async def banners(self) -> list[dict]:
        return (await self.client.get("/v1/notifications/banners")).json()["items"]


class Scene:
    def __init__(self, app, client, clock, heard) -> None:
        self.app, self.client, self.clock, self.heard = app, client, clock, heard
        self.mac, self.entries, self.readable = Mac(client), [], True
        self.scheduler = DueScheduler(app, clock=Hands(clock))
        self._told = len(heard)
        app.state.brief_sources[sources.CALENDAR] = self._read

    async def _read(self, _app, _window):
        if not self.readable:
            raise ConnectionError
        return sources.Reading(sources.OK, tuple(self.entries))

    def entry(self, title="Interview, Marsh Mill", *, minutes: float = 60, id="e1") -> Event:
        start = self.clock() + timedelta(minutes=minutes)
        made = Event(id, title, start, start + timedelta(hours=1))
        self.entries.append(made)
        return made

    def restart(self) -> None:
        """What a new engine process knows: the rows and nothing else."""
        self.app.state.look_ahead._seen.clear()
        self.scheduler = DueScheduler(self.app, clock=Hands(self.clock))

    async def turn(self) -> None:
        """One pass of the scheduler, and what the Mac does about it."""
        await self.scheduler.fire_due(self.clock())
        await self.scheduler.settle()
        await self.mac_hears()

    async def mac_hears(self) -> None:
        while self._told < len(self.heard):
            kind, data = self.heard[self._told]
            self._told += 1
            if kind == "notification.line":
                await self.mac.hear(data["notificationId"])

    async def run(self, *, minutes: float) -> None:
        """Let this much time pass, stopping at each moment something is due and at least every five minutes."""
        end = self.clock() + timedelta(minutes=minutes)
        while True:
            await self.turn()
            now = self.clock()
            if now >= end:
                return
            due = await self.scheduler.next_due()
            await self.mac_hears()
            soonest = min(t for t in (due, now + timedelta(minutes=5), end) if t is not None)
            self.clock.now = max(soonest, min(now + STEP, end)).astimezone(now.tzinfo)

    async def occasions(self) -> list[dict]:
        return (await self.client.get("/v1/occasions")).json()["items"]

    async def rows(self, sql: str) -> list[tuple]:
        async with self.app.state.store.pool.connection() as conn:
            return await (await conn.execute(sql)).fetchall()


def minutes_between(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 60
