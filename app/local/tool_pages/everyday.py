"""The tools the engine does itself."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any

from app.local import cards
from app.local.chief_of_staff import commitments
from app.local.chief_of_staff.brief import now_and_zone
from app.local.chief_of_staff.store import ChiefStore
from app.local.memory_store import records
from app.local.memory_store.store import MemoryStore
from app.local.tool_pages.contracts import Example, Now, Profile, Verified, used
from app.local.tools import builtin as b
from app.local.tools import calc, runtime
from app.local.tools.runtime import CallContext
from app.local.voice import reminder_store as rs

_SUM = "18% of 240"


async def _work_it_out(app) -> list[Verified]:
    call = runtime.call(app, b.CALC, {"expression": _SUM}, CallContext(session_id=None, turn_id=None), calc.execute)
    return [await used("Calculator", call, lambda out: out.line)]


def _list(app, items: list[cards.ChecklistItem], *, to_do: bool = True) -> cards.Checklist:
    return cards.Checklist(timeZone=rs.device_zone(getattr(app.state, "settings", None)), items=items[:cards.MOST], more=len(items) > cards.MOST, toDo=to_do)


def _item(title: str, due: datetime | date | None = None, group: str | None = None, *, overdue: bool = False) -> cards.ChecklistItem:
    return cards.ChecklistItem(title=title, due=due, overdue=overdue, list=group)


def _coming(kind: str, label: str, empty: str) -> Callable[[Any], Awaitable[list[Now]]]:
    async def read(app) -> list[Now]:
        found = await rs.ReminderStore.for_pool(app.state.store.pool).list_scheduled(kind)
        return [Now(label, _list(app, [_item(i.label or i.text or label, i.fire_at) for i in found], to_do=kind == rs.KIND_REMINDER), empty)]
    return read


async def _promises(app) -> list[Now]:
    now, zone = now_and_zone(app)
    today = now.astimezone(zone).date()
    found = await commitments.Commitments.for_app(app).in_state(*commitments.ACTIVE)
    return [Now(label, _list(app, [_item(c.what, c.due_on, c.person, overdue=c.days_late(today) > 0) for c in found if c.direction == way]), empty)
            for way, label, empty in ((commitments.I_OWE, "What you promised", "You have no open promise written down."),
                                      (commitments.OWED_TO_ME, "What you are waiting for", "You are waiting for nothing that is written down."))]


async def _remembered(app) -> list[Now]:
    found = await MemoryStore.for_app(app).items(state=records.ACTIVE, limit=cards.MOST)
    return [Now("What Vox remembers", _list(app, [_item(i.content) for i in found], to_do=False), "Vox remembers nothing yet. Tell it to remember something.")]


async def _todays_brief(app) -> list[Now]:
    found = await ChiefStore.for_app(app).latest()
    label = f"The brief of {found.for_day:%B} {found.for_day.day}" if found else "The newest brief"
    return [Now(label, cards.Note(text=found.spoken if found else ""), "There is no brief yet.")]


PROFILES = (
    Profile("calculator", {b.CALC: "Work out a sum"}, "Vox works sums out by rule, never by guessing.",
            (Example("What is 18 percent of 240?", icon="sum"), Example("What is 96 divided by 8?", icon="sum")), verify=_work_it_out, asks=_SUM,
            placeholder="Type a sum..."),
    Profile("reminders", {b.REMINDER_CREATE: "Set a reminder", b.REMINDER_LIST: "Read your reminders", b.REMINDER_CANCEL: "Cancel a reminder"},
            "These are Vox's own reminders. Apple Reminders is a tool of its own.",
            (Example("What reminders do I have?", icon="list"), Example("Remind me tomorrow at nine in the morning to water the plants", "ask")),
            now=_coming("reminder", "Coming up", "No reminder is set."), placeholder="Ask about your reminders..."),
    Profile("timers", {b.TIMER_START: "Start a timer", b.TIMER_STATUS: "Say how long is left", b.TIMER_CANCEL: "Cancel a timer"},
            "A timer is forgotten once it has rung.",
            (Example("How much time is left on my timer?", icon="clock"), Example("Set a timer for one minute", "does")),
            now=_coming("timer", "Running now", "No timer is running."), placeholder="Ask about your timers..."),
    Profile("memory", {b.MEMORY_REMEMBER: "Remember something", b.MEMORY_RECALL: "Look up what you told it",
                       b.MEMORY_CORRECT: "Correct what it remembers", b.MEMORY_FORGET: "Forget something"},
            "Vox remembers only what you ask it to. The Memory page shows it all, and you can remove any of it there.",
            (Example("What do you remember about me?", icon="person"), Example("Remember that I like short answers", "does")), now=_remembered,
            placeholder="Ask what Vox remembers..."),
    Profile("commitments", {b.COMMITMENT_NOTE: "Write down a promise", b.COMMITMENT_LIST: "Read your promises",
                            b.COMMITMENT_CLOSE: "Mark one as done"},
            "Vox never writes to the people named in them.", (Example("What did I promise?", icon="list"), Example("What am I waiting for?", icon="clock")), now=_promises,
            placeholder="Ask about your promises..."),
    Profile("morning_brief", {b.BRIEF_READ: "Read today's brief or the weekly review"},
            "It is put together by rule from what you already have. No model chooses what matters.",
            (Example("What's my brief?", icon="page"), Example("Weekly review", icon="calendar")), now=_todays_brief, placeholder="Ask for your brief..."),
)
