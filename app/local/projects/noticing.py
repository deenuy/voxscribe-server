""""Vox noticed ...": a session with Ask outside projects leaves at most a few questions to the person.

The reading is the one that projects have (learning.py): what the person stated is taken out by rule, the local model
proposes notes, and code keeps a note only when it rests on their own words. The difference is what comes of it. Here a
note is a proposal ("You said you prefer morning meetings. Keep it?"), and nothing uses it before the person's yes
(app/local/memory_store/noticed.py).

It is off until the person turns it on, and no question from before that is read. Not read at all: what was said aloud in a
conversation, recordings, files, web pages and answers. On a day on which AT_MOST_A_DAY proposals were made nothing more is
read, and what was asked waits for the next day.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime

from app.local.ask import prompts
from app.local.ask.models import TASK, Models
from app.local.ask.offline import overlap
from app.local.ask.personal.store import NOT_A_SPECIALIST
from app.local.context import device_zone, zone
from app.local.memory_store import records as r
from app.local.memory_store import service
from app.local.memory_store.noticed import AT_MOST_A_DAY, Noticed
from app.local.memory_store.scan import scan
from app.local.memory_store.voice import fact_of
from app.local.observability import trace as traces
from app.local.projects import learning
from app.local.projects.learning import (
    MODEL_TIMEOUT_S,
    MOST_QUESTIONS,
    QUIET,
    SESSIONS_AT_ONCE,
    Note,
    Said,
)
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.projects.noticing")

_KINDS = (r.FACT, r.PREFERENCE)

# Whom a sentence is about. "My sister prefers tea" must not come back as "I prefer tea".
_WHO = re.compile(r"\b(?:sister|brother|mother|father|mum|mom|dad|parent|son|daughter|child|children|kid|wife|husband|partner|boyfriend|girlfriend|uncle|aunt"
                  r"|cousin|nephew|niece|grand\w+|friend|neighbou?r|boss|manager|colleague|doctor|dentist|teacher|he|she|they)s?\b", re.IGNORECASE)
_SELF = re.compile(r"\b(?:i|i'm|i've|i'd|my|me|we|our|us)\b", re.IGNORECASE)


def same_person(note: str, statement: str) -> bool:
    """Each person the statement names is in the note, and a note that speaks as the person rests on one that does."""
    def people(text: str) -> set[str]:
        return {w.casefold().rstrip("s") for w in _WHO.findall(text)}
    return people(statement) == people(note) and (_SELF.search(statement) is not None or _SELF.search(note) is None)


def proposals(notes: Sequence[Note], session: Sequence[Said], thread: str, most: int) -> list[r.NewItem]:
    """Of the model's notes those that say what the person said. The words of the source are looked for, not taken on faith."""
    out: list[r.NewItem] = []
    everything = [s for said in session for s in said.stated]
    for note in notes:
        text = " ".join(note.text.replace("’", "'").split())
        text = text[:1].upper() + text[1:]
        if note.kind.strip().casefold() not in _KINDS or not learning.rests_on(text, everything) or scan(text) is not None:
            continue
        source = max(everything, key=lambda s: overlap(text, s)).replace("’", "'")
        if learning.points_away(text) or not same_person(text, source) or any(r.same_words(text, o.content) for o in out):
            continue
        subject, predicate = fact_of(text)
        out.append(r.NewItem(scope=r.PERSON, type=r.SEMANTIC, content=text, source_kind=r.SOURCE_SESSION, source_ref=thread, subject=subject, predicate=predicate))
    return out[:most]


async def read(app, thread: str, since: datetime, models: Models, most: int) -> int:
    """Reads one session and keeps what it leaves to ask. Raises ModelFailed when the model is not there: nothing was marked."""
    epoch = await Noticed.for_app(app).epoch()
    rows = await learning.rows(app, "SELECT id, question, CASE WHEN answer_left_out THEN '' ELSE answer END AS answer, checks, gaps FROM ask_runs WHERE thread_id = %s AND project_id IS NULL AND learned_at IS NULL AND NOT left_out"
                                    " AND created_at >= %s ORDER BY created_at DESC, id LIMIT %s", (thread, since, MOST_QUESTIONS * 5))
    session = [learning.said_in(row) for row in reversed(rows[:MOST_QUESTIONS])]
    notes: list[Note] = []
    if told := learning.as_told(session):       # a session in which nothing is stated asks no model
        notes = learning.notes_in(await models.ask("notice", f"{prompts.get('notice')}{TASK}{told}", timeout_s=MODEL_TIMEOUT_S))
    made = await Noticed.for_app(app).propose([str(row["id"]) for row in rows], proposals(notes, session, thread, most), only_if=epoch)
    if made:
        service.embed_soon(app)
    log.info("noticing: read a session questions=%d notes=%d proposed=%d", len(session), len(notes), made)
    return made


async def round_for_tenant(app, now: datetime | None = None, models: Models | None = None) -> int:
    """Every session outside projects that is over, for the tenant in scope. How many were read."""
    if product_mode(app) != "personal":
        return 0
    store = Noticed.for_app(app)
    if (since := await store.learning()) is None:
        return 0
    models, now = models or Models(app, feature="memory_upkeep"), now or datetime.now(UTC)
    if models.offline:
        return 0
    today = now.astimezone(zone(device_zone(app.state.settings))).replace(hour=0, minute=0, second=0, microsecond=0)
    left, done = AT_MOST_A_DAY - await store.made_since(today), 0
    # The whole session has to be quiet, and only its questions from after the switch count.
    over = await learning.rows(app, f"SELECT thread_id FROM ask_runs WHERE project_id IS NULL AND learned_at IS NULL AND NOT left_out AND created_at >= %s AND {NOT_A_SPECIALIST.format('ask_runs')} GROUP BY 1"
                                    " HAVING max(greatest(created_at, finished_at)) < %s ORDER BY max(created_at) LIMIT %s", (since, now - QUIET, SESSIONS_AT_ONCE))
    for row in over:
        if left <= 0:
            break
        async with traces.job(app, "noticing"):
            left -= await read(app, str(row["thread_id"]), since, models, left)
        done += 1
    return done
