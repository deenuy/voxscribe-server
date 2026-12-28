"""The changes a run may propose, and which of their arguments the engine writes (VOX-AGT-006 item 2).

A read-back is filled from the arguments, so an argument that only describes another one has to be true
of it: "tomorrow at nine" beside an instant, a reminder's words beside its number. In a voice turn one
parser makes both. In a run a model makes the arguments, and a yes to its description would be a yes to
something else. So the model is asked only for what decides the change, and the engine writes the rest
from that: the instant and its words from the time on the person's clock (a model asked for UTC
gave nine o'clock there, which was four in the morning), the words of a reminder from the reminder.

A changing tool with no entry here is not offered to any run. To add one, say which arguments the engine
writes and how; an entry with none states that every argument the read-back shows is the one that acts.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.local.tools import builtin
from app.local.tools.runtime import ToolFailed
from app.local.tools.spec import ToolSpec, validate_value
from app.local.voice import spoken_time as st

BAD_TIME, UNKNOWN_ITEM = "bad_time", "unknown_item"

LOCAL_TIME = {"type": "string", "maxLength": 16, "pattern": r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}",
              "description": "the day and the time on the person's clock, like 2026-12-29T09:00"}


@dataclass(frozen=True)
class Change:
    """`written`: the arguments the engine writes. `asks`: what a model is asked for in their place.
    `write(app, given)` returns the written ones, from what the model gave."""

    written: tuple[str, ...] = ()
    asks: Mapping[str, dict] = field(default_factory=dict)
    write: Callable[[Any, dict], Awaitable[dict]] | None = None


def person_zone(app):
    """(name, zone) of the engine's place, which is where a time that is said is meant."""
    from app.local.voice.reminder_store import device_zone, zone  # lazy: no import cycle

    name = device_zone(getattr(app.state, "settings", None))
    return name, zone(name)


def _in_full(instant: datetime, tz) -> str:
    """The day by its date and never as "tomorrow": the person may answer on another day."""
    words = st.say_moment(instant, now=instant - timedelta(days=30), tz=tz)
    return words[:1].upper() + words[1:]


async def _reminder(app, given: dict) -> dict:
    clock = getattr(app.state, "clock", None)
    now, (name, tz) = clock() if clock else datetime.now(UTC), person_zone(app)
    try:
        at = datetime.fromisoformat(given["local_time"]).replace(tzinfo=tz)
    except ValueError:                  # the shape of a time, and no such day or hour
        raise ToolFailed(BAD_TIME) from None
    # Past, or a year or more away (the words name no year), or a time that the change of the clocks
    # skips or gives twice (the words would not say which).
    if not now < at <= now + st.MAX_REMINDER_AHEAD or at.utcoffset() != at.replace(fold=1).utcoffset():
        raise ToolFailed(BAD_TIME)
    return {"fire_at": at.astimezone(UTC).isoformat(), "when": _in_full(at, tz), "time_zone": name}


async def _cancelled_reminder(app, args: dict) -> dict:
    from app.local.voice import reminder_store as rs  # lazy: no import cycle

    waiting = await rs.ReminderStore.for_voice(app).list_scheduled(rs.KIND_REMINDER)
    item = next((i for i in waiting if i.id == args["reminder_id"]), None)
    if item is None or not item.text:
        raise ToolFailed(UNKNOWN_ITEM)
    return {"when": _in_full(item.fire_at, person_zone(app)[1]), "text": item.text}


CHANGES: dict[str, Change] = {
    builtin.REMINDER_CREATE: Change(("fire_at", "when", "time_zone"), {"local_time": LOCAL_TIME}, _reminder),
    builtin.REMINDER_CANCEL: Change(("when", "text"), write=_cancelled_reminder),
}


def change_of(app, name: str) -> Change | None:
    return (getattr(app.state, "run_changes", None) or {}).get(name) or CHANGES.get(name)


def asked_args(spec: ToolSpec) -> dict:
    """The schema a model is shown and its arguments are checked against: the record's own, without
    what the engine writes and with what the model is asked for instead."""
    schema, change = spec.record()["args"], CHANGES.get(spec.name) or Change()
    return {**schema,
            "properties": {**{k: v for k, v in schema["properties"].items() if k not in change.written}, **change.asks},
            "required": [*(k for k in schema["required"] if k not in change.written), *change.asks]}


async def complete(app, spec: ToolSpec, args: Any) -> dict:
    """What a model gave, checked, and what the engine writes beside it. Raises ArgsError, also when the
    model gave an argument that is the engine's, and ToolFailed when nothing true can be written."""
    change = change_of(app, spec.name)
    if change is None or change.write is None:
        return spec.validate_args(args)
    given = validate_value(asked_args(spec), args)
    kept = {k: v for k, v in given.items() if k not in change.asks}
    return spec.validate_args({**kept, **await change.write(app, given)})
