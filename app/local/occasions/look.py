"""The look ahead (VOX-SCH-003, VOX-JDG-002): the calendar of the next 26 hours, read every five minutes.

The due-item scheduler asks for the next time something has to be told, at least once a minute. That is when the calendar
is looked at again, once the last look is five minutes old. A look runs beside the scheduler: it is waited for a second at
most, so a slow helper never keeps a reminder waiting, and one that ends later wakes the scheduler.

It reads through the tool runtime and the helper, like a question about the calendar, and changes nothing there. A calendar
that cannot be read changes no occasion: nothing is guessed. Titles stay in the memory of this process, for the screen and
the sentence, until the next look.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.local import tenancy
from app.local.chief_of_staff import sources, watch
from app.local.chief_of_staff.triage import Event
from app.local.occasions import store as s
from app.local.tools.network import product_mode
from app.local.voice.reminder_store import device_zone, zone

log = logging.getLogger("app.local.occasions.look")

EVERY = timedelta(minutes=5)
AHEAD = timedelta(hours=26)
WIDE = timedelta(hours=48)              # with nudges on, which look for what overlaps in two days (app/local/nudges/)
SLACK = timedelta(seconds=10)           # the scheduler asks once a minute; a second too early is not a minute too late
WAIT_S = 1.0                            # for a look, before the scheduler goes on without it
AT_ONCE = timedelta(seconds=2)          # what is due already is asked for again after this, and not in a tight loop
NEVER_LOOKED = "never_looked"


@dataclass
class Seen:
    """What the last look of one tenant gave."""

    tried_at: datetime | None = None
    good_at: datetime | None = None
    state: str = NEVER_LOOKED           # ok, not_connected, failed
    noted_at: datetime | None = None
    titles: dict[tuple[str, datetime], str] = field(default_factory=dict)
    events: tuple[Event, ...] = ()      # as they were read, for the nudges. In memory only
    running: asyncio.Task | None = None


class LookAhead:
    def __init__(self, app) -> None:
        self._app = app
        self._seen: dict[str | None, Seen] = {}

    @classmethod
    def of(cls, app) -> LookAhead:
        """The one of this engine."""
        look = getattr(app.state, "look_ahead", None)
        if look is None:
            look = app.state.look_ahead = cls(app)
        return look

    # ── time ─────────────────────────────────────────────────────────────────

    def now(self) -> datetime:
        clock = getattr(self._app.state, "clock", None)
        return clock() if clock is not None else datetime.now(UTC)

    def zone(self):
        return zone(device_zone(getattr(self._app.state, "settings", None)))

    @property
    def seen(self) -> Seen:
        return self._seen.setdefault(tenancy.current_tenant(), Seen())

    def forget(self, tenant: str | None) -> None:
        """Their data was erased."""
        gone = self._seen.pop(tenant, None)
        if gone is not None and gone.running is not None:
            gone.running.cancel()

    def title_of(self, x: s.Occasion) -> str | None:
        return self.seen.titles.get((x.entry, x.starts_at))

    @property
    def _wide(self) -> bool:
        return bool(getattr(getattr(self._app.state, "settings", None), "nudges", False))

    # ── looking ──────────────────────────────────────────────────────────────

    async def fresh(self, *, within: timedelta = EVERY, wait_s: float | None = None) -> bool:
        """Look, unless the last look is younger than `within`. True when the calendar was read by the end of it."""
        seen, now = self.seen, self.now()
        if seen.running is None or seen.running.done():
            if seen.tried_at is not None and now - seen.tried_at < within - SLACK:
                return seen.state == sources.OK
            seen.tried_at = now
            seen.running = asyncio.create_task(self._look(seen, now), name="look-ahead")
        done, _ = await asyncio.wait({seen.running}, timeout=wait_s or WAIT_S)
        if not done:                    # it goes on; whoever waits for a time is told when it is there
            seen.running.add_done_callback(lambda _task: self.wake())
        return bool(done) and seen.state == sources.OK

    def wake(self) -> None:
        """Something changed: the scheduler plans its next look at the clock again."""
        scheduler = getattr(self._app.state, "due_scheduler", None)
        if scheduler is not None:
            scheduler.notify()

    async def _look(self, seen: Seen, now: datetime) -> None:
        try:
            reading = await self._read(now)
            seen.state = reading.state
            if reading.state != sources.OK:
                log.info("look ahead: calendar %s", reading.state)
                return
            seen.events = reading.items
            entries = [e for e in _entries(reading.items, now) if e.starts_at < now + AHEAD]
            if await s.OccasionStore.for_app(self._app).follow(entries, now, now + AHEAD):
                self.wake()
            seen.titles = {(e.entry, e.starts_at): e.title for e in entries}
            seen.good_at = now
            if seen.noted_at is None or now - seen.noted_at >= timedelta(hours=1):
                seen.noted_at = now     # a look ahead that stops for a day is said in the next brief (watch.py)
                await watch.done(self._app, watch.CALENDAR, True)
        except Exception as exc:  # noqa: BLE001 - the next look is in five minutes
            seen.state = sources.FAILED
            log.warning("look ahead: failed error=%s", type(exc).__name__)

    async def _read(self, now: datetime) -> sources.Reading:
        read = getattr(self._app.state, "brief_sources", {}).get(sources.CALENDAR, sources.calendar)
        start = now.astimezone(self.zone())
        return await asyncio.wait_for(read(self._app, sources.Window(start, start + (WIDE if self._wide else AHEAD))), sources.TIMEOUT_S)

    # ── for the scheduler (AlsoDue) ──────────────────────────────────────────

    async def next_at(self) -> datetime | None:
        """The next time somebody has to be told something."""
        if product_mode(self._app) != "personal":
            return None
        store = s.OccasionStore.for_app(self._app)
        settings = await store.settings()
        if settings.off:
            return None                 # nobody is told anything, so nobody looks
        await self.fresh()
        now = self.now()
        times = [t for x in await store.ahead(now) if (t := tell_at(x, settings)) is not None]
        return max(min(times), now + AT_ONCE) if times else None

    async def due(self) -> None:
        return None                     # telling is Teller's (tell.py)


def tell_at(x: s.Occasion, settings: s.Settings) -> datetime | None:
    """When the person hears of it next; None when they do not."""
    if not x.tell:
        return None
    if x.again_at is not None:
        return x.again_at
    before = settings.before(x.kind)
    return x.starts_at - before if x.state in s.AHEAD and before is not None else None


def _entries(items: tuple[Event, ...], now: datetime) -> list[s.Entry]:
    """The entries that have not begun, without all-day ones. One appointment in two calendars is one."""
    found, same = [], set()
    for e in sorted(items, key=lambda e: e.id):
        about = (" ".join(e.title.split()).casefold(), e.start, e.end)
        if e.all_day or e.start <= now or about in same:
            continue
        same.add(about)
        found.append(s.Entry(s.digest(e.id), s.digest(s.series_of(e.id)), e.title, e.calendar,
                             e.start.astimezone(UTC), e.end.astimezone(UTC)))
    return found
