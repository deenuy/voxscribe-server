"""What helps a person use a tool, on its own page (VOX-CTL-006 items 11 to 14): what to say, what it never does, which of
its parts work, and the next thing to do when one does not. The words are here so that a new tool needs no new client.

    guide(app, row)     for an entry of listing.tools(). It asks the calendar helper for its state and nothing else

Every example is one that the assistant answers with this tool; tests/tool_graphs/test_guide.py asks each of them.
"""
from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.local.connectors.services import KEY_LOST, NO_SECRET, REFUSED
from app.local.tools import apple
from app.local.tools.network import REASON_PRIVACY

READ, ASK, DOES = "read", "ask", "does"     # it only reads; it asks before it adds; it does it at once


@dataclass(frozen=True)
class Example:
    text: str
    effect: str = READ


@dataclass(frozen=True)
class Part:
    label: str
    state: str                  # a code the client has a word for


@dataclass(frozen=True)
class Setup:
    """The next thing the person has to do."""

    badge: str                  # in two words
    title: str
    text: str
    command: str | None = None  # to copy, never run by the engine
    note: str | None = None


@dataclass(frozen=True)
class Guide:
    runsOn: str                 # the machine or the provider
    parts: list[Part] = field(default_factory=list)
    setup: Setup | None = None
    examples: list[Example] = field(default_factory=list)
    limits: str | None = None


EXAMPLES: dict[str, tuple[Example, ...]] = {
    "calculator": (Example("What is 18 percent of 240?"), Example("What is 96 divided by 8?")),
    "weather": (Example("What's the weather in Toronto?"), Example("Will it rain in Halifax tomorrow?")),
    "web_search": (Example("Search the web for the latest version of Python"), Example("Look up the height of the CN Tower")),
    "reminders": (Example("What reminders do I have?"), Example("Remind me tomorrow at nine in the morning to water the plants", ASK)),
    "timers": (Example("How much time is left on my timer?"), Example("Set a timer for one minute", DOES)),
    "memory": (Example("What do you remember about me?"), Example("Remember that I like short answers", DOES)),
    "commitments": (Example("What did I promise?"), Example("What am I waiting for?")),
    "morning_brief": (Example("What's my brief?"), Example("Weekly review")),
    "book_library": (Example("Find a book about leadership in my library"),),
    "apple-calendar-and-reminders": (
        Example("What's on my calendar tomorrow?"), Example("What's in my Apple Reminders?"),
        Example("Add lunch to my calendar tomorrow at noon", ASK), Example("Add coffee to my Apple Reminders", ASK)),
}
LIMITS = {
    "calculator": "Vox works sums out by rule, never by guessing.",
    "weather": "Only the name of the place is sent.",
    "web_search": "Vox sends only the words to look up, and never opens or signs in to a page for you.",
    "reminders": "These are Vox's own reminders. Apple Reminders is a tool of its own.",
    "timers": "A timer is forgotten once it has rung.",
    "memory": "Vox remembers only what you ask it to. The Memory page shows it all, and you can remove any of it there.",
    "commitments": "Vox never writes to the people named in them.",
    "morning_brief": "It is put together by rule from what you already have. No model chooses what matters.",
    "book_library": "Vox can't change or add a book. What it reads is not kept.",
    "apple-calendar-and-reminders": "Vox can't edit or delete entries. Notes, locations and attendees stay inside the helper.",
}

_model: str | None = None


async def machine() -> str:
    """What this computer is called by its maker, "Mac mini" for one. Asked once."""
    global _model
    if _model is None:
        _model = "Your engine's computer"
        if sys.platform == "darwin":
            try:
                ask = await asyncio.create_subprocess_exec("/usr/sbin/system_profiler", "-json", "SPHardwareDataType",
                                                           stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                async with asyncio.timeout(5):
                    out, _ = await ask.communicate()
                _model = str(json.loads(out)["SPHardwareDataType"][0]["machine_name"])[:60]
            except (OSError, TimeoutError, ValueError, KeyError, IndexError):
                pass
    return _model


# ── the calendar helper ──────────────────────────────────────────────────────

_OPEN = 'open "$HOME/Applications/VoxScribe Calendar Helper.app"'
_MISSING = "Missing a calendar? Check that its account is turned on in Calendar on the {mac}, even if you see it on another Mac."


async def _helper(app) -> tuple[str, dict[str, str]]:
    """(the helper's own state, the access it has)."""
    try:
        return "running", await apple.status(apple.folder_of(app))
    except apple.ToolFailed as exc:
        if exc.code != apple.ABSENT:
            return "not_answering", {}
        return "not_running" if (Path.home() / "Applications/VoxScribe Calendar Helper.app").exists() else "not_installed", {}


async def _apple(app, mac: str) -> tuple[list[Part], Setup | None]:
    helper, access = await _helper(app)
    calendars, reminders = access.get("calendar", "unknown"), access.get("reminders", "unknown")
    parts = [Part("Helper", helper), Part("Calendars", calendars), Part("Reminders", reminders)]
    note = _MISSING.format(mac=mac)
    if helper == "not_installed":
        return parts, Setup("Install helper", f"Install the helper on your {mac}",
                            f"Vox needs a small app on that Mac that holds your calendar permission. Run this in the engine's folder on the {mac}. "
                            "It is built there, downloads nothing, and starts when you sign in.", "./helper/install.sh", note)
    if helper != "running":
        return parts, Setup("Start helper", f"Start the helper on your {mac}", "It is installed and does not answer. Run this there, or open it "
                            "from the Applications folder in your home folder.", _OPEN, note)
    if apple.GRANTED == calendars == reminders:
        return parts, None
    if "not_asked" in (calendars, reminders):
        return parts, Setup("Allow access", f"Allow access on your {mac}",
                            f"The helper is running and waits for your permission. At the screen of the {mac}, open VoxScribe Calendar Helper, press "
                            "\"Ask for access\", and allow calendars, then reminders. Only you can do this.", _OPEN, note)
    return parts, Setup("Allow access", f"Allow access on your {mac}",
                        "macOS does not ask a second time. Open System Settings, then Privacy & Security, and give VoxScribe Calendar Helper full "
                        "access under Calendars and under Reminders.", _OPEN, note)


# ── every tool ───────────────────────────────────────────────────────────────


def _parts(row: dict[str, Any]) -> list[Part]:
    why, works = row["reasonCode"], row["state"] == "ready"
    offline = why == REASON_PRIVACY
    if row["network"] == "none":
        return [Part("Built in", "working" if works else "not_available"), Part("Works offline", "yes")]
    parts = [Part("Internet", "off" if offline else "allowed")] if row["network"] == "remote" else []
    waits = offline or why in (NO_SECRET, KEY_LOST, REFUSED)
    parts.append(Part("Server", "working" if works else "unknown" if waits else "not_answering"))
    if row["needsSecret"]:
        parts.append(Part("Key", "needed" if why in (NO_SECRET, KEY_LOST) else "refused" if why == REFUSED else "saved"))
    return parts


async def guide(app, row: dict[str, Any], provider: str | None) -> Guide:
    mac, tool_id = await machine(), row["id"]
    parts, setup = await _apple(app, mac) if tool_id == "apple-calendar-and-reminders" and row["state"] != "not_available" else (_parts(row), None)
    return Guide(provider if row["network"] == "remote" and provider else mac, parts, setup, list(EXAMPLES.get(tool_id, ())), LIMITS.get(tool_id))
