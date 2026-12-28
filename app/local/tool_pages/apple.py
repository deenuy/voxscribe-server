"""Apple Calendar and Reminders, through the helper app on the engine's Mac (docs/tools/apple-calendar-and-reminders.md).

Whether the helper is installed is told from the app itself, whether it runs from its answer, and what it may do from
macOS. Calendars and reminders are separate permissions: either one is enough to use that half.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from app.local.machine import machine
from app.local.tool_pages.contracts import (
    Connection,
    Example,
    Health,
    Now,
    Part,
    PartState,
    Profile,
    Row,
    Step,
    Verified,
    used,
)
from app.local.tools import apple, runtime
from app.local.tools import builtin as b
from app.local.tools.runtime import CallContext, ToolFailed, ToolOutcome
from app.local.voice.apple_dialog import card_of

_OPEN = 'open "$HOME/Applications/VoxScribe Calendar Helper.app"'
_USES = {"calendar": (b.APPLE_EVENTS, b.APPLE_CREATE_EVENT), "reminders": (b.APPLE_REMINDERS, b.APPLE_CREATE_REMINDER)}
_PANE = {"calendar": "Privacy_Calendars", "reminders": "Privacy_Reminders"}
_LABEL = {"calendar": "Calendars", "reminders": "Reminders"}


def _app() -> Path:
    return Path.home() / "Applications/VoxScribe Calendar Helper.app"


def is_installed() -> bool:
    return (_app() / "Contents/MacOS/calendar-helper").is_file()


async def helper(app) -> tuple[PartState, dict[str, str], str | None]:
    """(the state of the app, what macOS lets it do, the code when it did not answer)."""
    try:
        return "running", await apple.status(apple.folder_of(app)), None
    except ToolFailed as exc:
        if exc.code == apple.ABSENT:
            return "not_running" if is_installed() else "not_installed", {}, exc.code
        return {apple.UNTRUSTED: "untrusted", apple.BAD_ANSWER: "outdated"}.get(exc.code, "not_answering"), {}, exc.code


def next_step(state: PartState, access: dict[str, str], mac: str) -> Step | None:
    """From where it is, the one thing that brings it further:

    not_installed -> not_running -> running and not_asked -> granted
                     untrusted, outdated, not_answering -> running        denied, restricted, write_only -> granted
    """
    away = f"Not at the {mac}? Screen Sharing on your own Mac shows its screen."
    note = f"Missing a calendar? Check that its account is turned on in Calendar on the {mac}, even if you see it on another Mac."
    match state:
        case "not_installed":
            return Step("Install helper", f"Install the helper on your {mac}",
                        f"Vox needs a small app on that Mac that holds your calendar permission. Run this in the engine's folder on the {mac}. "
                        "It is built there, downloads nothing, and starts when you sign in.", "./helper/install.sh", note)
        case "outdated":
            return Step("Update helper", f"Update the helper on your {mac}", "The helper and the engine are of different versions. Run this in the "
                        f"engine's folder on the {mac}. macOS may ask for your permission again.", "./helper/install.sh")
        case "untrusted":
            return Step("Restart helper", f"Restart the helper on your {mac}", "The engine did not accept the helper, because its private folder or "
                        "its token is not as it should be. Quit VoxScribe Calendar Helper and open it again.", _OPEN)
        case "not_running" | "not_answering":
            return Step("Start helper", f"Start the helper on your {mac}", "It is installed and does not answer. Run this there, or open it from the "
                        "Applications folder in your home folder.", _OPEN, note, f"Start it on the {mac}", f"It was started on the {mac}.")
    waiting = [_LABEL[k] for k, v in access.items() if v == "not_asked"]
    if waiting:
        return Step("Allow access", f"Allow access on your {mac}",
                    f"The helper is running and waits for your permission. At the screen of the {mac}, open VoxScribe Calendar Helper, press "
                    f"\"Ask for access\", and allow {' and '.join(waiting).lower()}. Only you can do this.", _OPEN, f"{away} {note}", f"Open it on the {mac}",
                    f"Its window is open on the {mac}. There, press \"Ask for access\" and then Allow. This page changes by itself.")
    refused = [_LABEL[k] for k, v in access.items() if v != apple.GRANTED]
    if refused:
        return Step("Allow access", f"Allow {' and '.join(refused).lower()} on your {mac}",
                    "macOS does not ask a second time. There, open System Settings, Privacy & Security, and give VoxScribe Calendar Helper full access "
                    f"under {' and under '.join(refused)}. You can leave it as it is if you do not want this half.", None, f"{away} {note}", f"Open the settings on the {mac}",
                    f"System Settings is open on the {mac}. Switch the helper on there. This page changes by itself.")
    return None


async def _health(app, row: Row) -> Health:
    if row["state"] == "not_available":
        return Health([Part("Helper", "not_available")])
    state, access, code = await helper(app)
    blocked = {record: code or apple.NOT_PERMITTED for kind, records in _USES.items() if access.get(kind) != apple.GRANTED for record in records}
    return Health([Part("Helper", state), *(Part(label, access.get(kind, "unknown")) for kind, label in _LABEL.items())],
                  next_step(state, access, await machine()), blocked)


async def _open_window(app) -> bool:
    """Open the helper's window, or the settings of macOS when it was refused. It opens one of these fixed things on the
    engine's own Mac and does nothing else: only a person at its screen can allow anything."""
    state, access, _code = await helper(app)
    if not is_installed():
        return False
    target = str(_app())
    if state == "running" and "not_asked" not in access.values():
        kind = next((k for k, v in access.items() if v != apple.GRANTED), None)
        if kind is None:
            return False
        target = f"x-apple.systempreferences:com.apple.preference.security?{_PANE[kind]}"
    asked = await asyncio.create_subprocess_exec("/usr/bin/open", target, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    async with asyncio.timeout(10):
        return await asked.wait() == 0


async def _now(app) -> list[Now]:
    """The next seven days and the open reminders, with the names the gate lets through."""
    start = datetime.now(UTC).replace(microsecond=0)
    found = []
    for label, record, args, empty in (
            ("The next 7 days", b.APPLE_EVENTS, {"start": start.isoformat(), "end": (start + timedelta(days=7)).isoformat()},
             "Nothing is on your calendar in the next 7 days."),
            ("Open reminders", b.APPLE_REMINDERS, {}, "You have no open reminders in Apple Reminders.")):
        out = await runtime.call(app, record, args, CallContext(session_id=None, turn_id=None), apple.executor(app, record))
        found.append(Now(label, card_of(app, out) if out.executed else None, empty, out.error_code))
    return found


def _count(what: str, out: ToolOutcome) -> str:
    return f"{'At least ' if out.result['more'] else ''}{out.result['result_count']} {what}"


async def _verify(app) -> list[Verified]:
    """Reads today's events and the open reminders, and says only how many there are."""
    now = datetime.now(UTC).replace(microsecond=0)
    done = []
    for kind, record, args, what in (
            ("calendar", b.APPLE_EVENTS, {"start": now.isoformat(), "end": (now + timedelta(days=1)).isoformat()}, "in the next 24 hours"),
            ("reminders", b.APPLE_REMINDERS, {}, "open")):
        call = runtime.call(app, record, args, CallContext(session_id=None, turn_id=None), apple.executor(app, record))
        done.append(await used(_LABEL[kind], call, partial(_count, what)))
    return done


PROFILES = (
    Profile("apple-calendar-and-reminders",
            {b.APPLE_EVENTS: "Read calendar events", b.APPLE_REMINDERS: "Read open reminders",
             b.APPLE_CREATE_EVENT: "Add an event", b.APPLE_CREATE_REMINDER: "Add a reminder"},
            "Vox can't edit or delete entries. Notes, locations and attendees stay inside the helper.",
            (Example("What's on my calendar tomorrow?", uses=b.APPLE_EVENTS, icon="calendar"), Example("What's in my Apple Reminders?", uses=b.APPLE_REMINDERS, icon="list"),
             Example("Add lunch to my calendar tomorrow at noon", "ask", b.APPLE_CREATE_EVENT),
             Example("Add coffee to my Apple Reminders", "ask", b.APPLE_CREATE_REMINDER)),
            connection=lambda _app: Connection("helper", "socket", "VoxScribe Calendar Helper", None, "Apple Calendar and Reminders on that Mac",
                                               "somebody_else"),
            health=_health, act=_open_window, now=_now, verify=_verify, asks="How many events you have in the next 24 hours, and how many open reminders",
            placeholder="Ask about your calendar or reminders..."),
)
