"""Writes a note when a conversation is over: quiet for QUIET, in Ask or by voice, and only when the person turned notes on.

Only what the person said is read, never an answer, and nothing from before the switch. The local model writes, and code decides what is kept: a note that names or numbers
something the person did not say, that looks like a secret or an order, or that is about somebody's health is not kept. With the model away the conversation stays unread
and is read later.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from app.local.ask import prompts
from app.local.ask.models import TASK, Models
from app.local.context import device_zone, zone
from app.local.memory_store.scan import scan
from app.local.notes.store import LATELY_CHARS, NOTE_CHARS, Notes
from app.local.observability import trace as traces
from app.local.projects.learning import rows
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.notes")
QUIET, AT_ONCE, TIMEOUT_S = timedelta(minutes=10), 5, 120
MOST_SAID, SAID_CHARS = 30, 400                 # messages of one conversation, the newest; and of each
_HEALTH = re.compile(r"\b(?:health\w*|ill(?:ness)?|sick\w*|disease|diagnos\w+|doctor|physician|hospital|clinic|surgery|operation|therap\w+|counsel\w+|medic\w+|pills?|dos(?:e|age)|symptoms?|pain\w*|cancer|"
                     r"diabet\w+|depress\w+|anxiety|panic|pregnan\w+|miscarriage|disabilit\w+|dement\w+|alzheimer\w*|suicid\w*|self-harm|addict\w+|rehab|blood pressure|migraines?)\b", re.I)
_NAMED = re.compile(r"\d+(?:[.,:]\d+)*|(?<=[a-z,;:] )[A-Z][\w'-]+")

# The first is what is over in Ask, outside projects and routines. The second what is over by voice. `last` is what a note has to have read to be complete.
_ASK = ("SELECT 'ask' AS kind, r.thread_id::text AS ref, max(r.created_at) AS last FROM ask_runs r LEFT JOIN conversation_notes n ON n.kind = 'ask' AND n.ref = r.thread_id::text"
        " WHERE r.project_id IS NULL AND r.routine_id IS NULL AND r.created_at >= %(since)s AND NOT coalesce(n.gone, false) GROUP BY r.thread_id, n.at"
        " HAVING max(greatest(r.created_at, r.finished_at)) < %(quiet)s AND (n.at IS NULL OR max(r.created_at) > n.at)")
_VOICE = ("SELECT 'voice' AS kind, t.meeting_id AS ref, max(t.started_at::timestamptz) AS last FROM turns t LEFT JOIN conversation_notes n ON n.kind = 'voice' AND n.ref = t.meeting_id"
          " WHERE coalesce(t.user_text, '') <> '' AND t.started_at::timestamptz >= %(since)s AND NOT coalesce(n.gone, false) GROUP BY t.meeting_id, n.at"
          " HAVING max(t.started_at::timestamptz) < %(quiet)s AND (n.at IS NULL OR max(t.started_at::timestamptz) > n.at)")
_SAID = {"ask": "SELECT question AS said FROM ask_runs WHERE thread_id = %s::uuid AND created_at >= %s ORDER BY created_at DESC LIMIT %s",
         "voice": "SELECT user_text AS said FROM turns WHERE meeting_id = %s AND started_at::timestamptz >= %s AND coalesce(user_text, '') <> '' ORDER BY turn_n DESC LIMIT %s"}


def fit(note: str, said: Sequence[str]) -> str | None:
    """The note as it may be kept, or None."""
    text = " ".join(note.replace("’", "'").replace("—", ", ").split()).strip(" \"'")
    everything = " ".join(said).replace("’", "'").casefold()
    if not text or re.match(r"none\b", text, re.I) or len(text) > NOTE_CHARS or scan(text) is not None or _HEALTH.search(text):
        return None
    return text if all(x.casefold() in everything for x in _NAMED.findall(text)) else None


async def read(app, kind: str, ref: str, last: datetime, since: datetime, models: Models) -> bool:
    said = [" ".join(r["said"].split())[:SAID_CHARS] for r in reversed(await rows(app, _SAID[kind], (ref, since, MOST_SAID)))]
    said = [s for s in said if scan(s) is None]
    note = None
    if len(" ".join(said).split()) >= 8:                # fewer words are a greeting or one short question
        told = "\n".join(f"{n}. {s}" for n, s in enumerate(said, 1))
        note = fit(await models.ask("note", f"{prompts.get('note')}{TASK}{told}", timeout_s=TIMEOUT_S, most=120), said)
    return await Notes.for_app(app).keep(kind, ref, last, note)


async def round_for_tenant(app, now: datetime | None = None, models: Models | None = None) -> int:
    """Every conversation that is over, for the tenant in scope. How many were read. Raises ModelFailed when the model is not there: nothing was marked."""
    if product_mode(app) != "personal" or (since := await Notes.for_app(app).since()) is None:
        return 0
    models, now, done = models or Models(app, feature="memory_upkeep"), now or datetime.now(UTC), 0
    if models.offline:
        return 0
    for row in await rows(app, f"SELECT * FROM ({_ASK} UNION ALL {_VOICE}) o ORDER BY last LIMIT {AT_ONCE}", {"since": since, "quiet": now - QUIET}):
        async with traces.job(app, "notes"):
            made = await read(app, row["kind"], row["ref"], row["last"], since, models)
        log.info("notes: read a conversation kind=%s kept=%s", row["kind"], made)
        done += 1
    return done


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
    return ("What you two talked about lately, as short notes. They say what was talked about and not what is true. Take one up only when it fits what they say now.\n" + "\n".join(out)) if out else ""
