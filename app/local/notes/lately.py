"""The last few notes for a step that writes to the person. It asks no model, so every part of the engine may use it."""
from __future__ import annotations

import logging
from datetime import datetime

from app.local.context import device_zone, zone
from app.local.notes.store import LATELY_CHARS, Notes
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.notes")

LEAD = "What you two talked about lately, as short notes."      # by which a conversation that is open finds them in its instructions


async def lately(app, *, but: str = "") -> str:
    """The last few notes, as lines with their day, for a step that writes to the person. Empty when notes are off or cannot be read."""
    try:
        store = Notes.for_app(app)
        if product_mode(app) != "personal" or await store.since() is None:
            return ""
        tz, out, left = zone(device_zone(app.state.settings)), [], LATELY_CHARS
        today = datetime.now(tz).date()
        for n in await store.lately(but=but):
            day = n.at.astimezone(tz).date()
            when = {0: "Today", 1: "Yesterday"}.get((today - day).days, f"{day:%A} {day.day} {day:%B}")
            if len(n.note) <= left:
                out.append(f"- {when}: {n.note}")
                left -= len(n.note)
    except Exception as exc:  # noqa: BLE001 - an answer without them is still an answer
        log.warning("notes: they could not be read error=%s", type(exc).__name__)
        return ""
    return (f"{LEAD} They say what was talked about and not what is true. Take one up only when it fits what they say now.\n" + "\n".join(out)) if out else ""
