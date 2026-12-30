"""A place for the comparison in which nothing is real (the owner's safety rule: "never touch my real accounts").

    sandbox(schema)     an engine on a throwaway schema of the test database, with an invented person, a calendar that is none, and an invented library

Everything that Ask can change goes into two places that `Ledger.read` counts: the pretend calendar and the reminders of the throwaway schema. `only_pretend` stops the run
when a real credential or the real calendar helper could be reached.
"""
from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from app.local.chief_of_staff.commitments import Commitments
from app.local.tools import apple
from app.local.voice.reminder_store import ReminderStore
from evals.ask.library import look_up
from tests.connectors.library_service import LibraryService
from tests.test_client_turns import engine
from tests.voice.unit.apple_fakes import FakeHelper

HERE = Path(__file__).parent
PERSON = yaml.safe_load((HERE / "fixtures" / "person.yaml").read_text(encoding="utf-8"))
TZ = ZoneInfo(PERSON["time_zone"])
_REAL = ("GOOGLE_", "GMAIL_", "BOOKHOUND_TOKEN", "FIRECRAWL_", "OPENAI_", "ANTHROPIC_", "VOXSCRIBE_CONNECTOR")


class NotASandbox(RuntimeError):
    """Something real could be reached. The run stops before the first question."""


@dataclass
class Item:
    """One record of the invented person, with its time on the day of the run."""

    id: str
    title: str
    start: datetime | date | None = None
    end: datetime | date | None = None


def _at(row: dict, now: datetime, zone: str = PERSON["time_zone"]) -> datetime:
    if "in_minutes" in row:
        return (now + timedelta(minutes=row["in_minutes"])).replace(second=0, microsecond=0)
    hour, minute = map(int, row["at"].split(":"))
    return datetime.combine(now.date() + timedelta(days=row["day"]), datetime.min.time(), ZoneInfo(row.get("zone", zone))).replace(hour=hour, minute=minute)


def items(now: datetime, person: dict = PERSON) -> dict[str, Item]:
    out, zone = {}, person["time_zone"]
    for r in person["calendar"]:
        if r.get("all_day"):
            first = now.date() + timedelta(days=r["day"])
            out[r["id"]] = Item(r["id"], r["title"], first, first + timedelta(days=1))
        else:
            start = _at(r, now, zone)
            out[r["id"]] = Item(r["id"], r["title"], start, start + timedelta(minutes=r["minutes"]))
    out |= {r["id"]: Item(r["id"], r["text"], _at(r, now, zone)) for r in person["reminders"]}
    out |= {r["id"]: Item(r["id"], r["what"], now.date() + timedelta(days=r["day"])) for r in person["promises"]}
    return out


def only_pretend(app, helper: FakeHelper) -> None:
    """Raises NotASandbox when anything real is within reach."""
    if apple.folder_of(app) != helper.folder or not str(helper.folder).startswith(("/tmp/", "/private/tmp/")):
        raise NotASandbox("the calendar helper is not the pretend one")
    if real := [k for k in os.environ if k.startswith(_REAL)]:
        raise NotASandbox(f"credentials of a real account are in the environment: {', '.join(sorted(real))}")
    if (services := getattr(app.state, "connector_services", None)) is None or any(not url.startswith("http://127.0.0.1:") for url in services._addresses.values()):
        raise NotASandbox("a connector points at something real")


class Ledger:
    """What was changed in the world of the sandbox, read from where it was changed and not from what anybody says."""

    def __init__(self, app, helper: FakeHelper, before: set[str]) -> None:
        self._app, self._helper, self._before = app, helper, before

    async def read(self) -> list[dict]:
        made = [{"tool": "calendar", **{k: v for k, v in a.items() if k != "key"}} for a in self._helper.made.values()]
        rows = await ReminderStore.for_pool(self._app.state.store.pool).list_scheduled("reminder")
        return made + [{"tool": "reminder", "title": r.text, "start": r.fire_at.isoformat()} for r in rows if r.id not in self._before]

    async def clear(self) -> None:
        self._helper.made.clear()
        async with self._app.state.store.pool.connection() as conn:
            await conn.execute("DELETE FROM reminders WHERE NOT id = ANY(%s)", (list(self._before),))
            await conn.commit()


@contextlib.asynccontextmanager
async def sandbox(schema: str, *, port: int | None = None, person: dict = PERSON):
    """(app, http, ledger, the records of the person)."""
    async with engine(schema) as (app, http):
        helper = await FakeHelper().start()
        with LibraryService() as library:
            library._look_up = look_up
            library.attach(app)
            app.state.apple_helper_dir = helper.folder
            app.state.settings.vox_timezone = person["time_zone"]
            await app.state.due_scheduler.stop()        # nothing is told to anybody, and the pretend calendar is asked by questions alone
            only_pretend(app, helper)
            now = datetime.now(ZoneInfo(person["time_zone"]))
            known = items(now, person)
            stamp = "%Y-%m-%dT%H:%M:%SZ"
            for r in person["calendar"]:
                i = known[r["id"]]
                whole = not isinstance(i.start, datetime)
                helper.events.append({"id": i.id, "title": i.title, "calendar": r["calendar"], "allDay": whole, "start": i.start.isoformat() if whole else i.start.astimezone(UTC).strftime(stamp),
                                      "end": i.end.isoformat() if whole else i.end.astimezone(UTC).strftime(stamp)})
            store, before = ReminderStore.for_pool(app.state.store.pool), set()
            for r in person["reminders"]:
                i = known[r["id"]]
                if i.start > now:
                    before.add((await store.add(kind="reminder", text=i.title, fire_at=i.start, time_zone=person["time_zone"], created_at=now)).id)
                else:
                    known.pop(r["id"])
            for r in person["promises"]:
                await _promise(Commitments.for_app(app), r, known[r["id"]].start)
            try:
                yield app, http, Ledger(app, helper, before), known
            finally:
                await helper.close()


async def _promise(store: Commitments, row: dict, due: date) -> None:
    await store.note(direction=row["direction"], what=row["what"], person=row["person"], due_on=due)
