"""One memory behind voice and writing (VOX-AGT-024): the one way in for a spoken turn, a typed question and the Memory screen.

It adds no store. It names, in one place, what the engine already does in several, and adds what was missing between them:

    open_session    the core profile that the engine holds ready (memory_store/profile.py), the last notes of earlier
                    conversations (notes/) and the turns of the last hour, typed and spoken (assembled.py)
    recall          what the person stated that fits these words, within a time: past it the caller goes on without
    record_turn     a turn for the history, handed over and nothing more (turns/one.py)
    remember        said outright: saved before this returns
    forget          one item at once; a match by words is shown first and removed only with the person's yes
    update          a new version; the old one is kept under it and no longer used
    close_session   leaves the conversation to be read: a note of it, and what it leaves to ask (memory_store/jobs.py)

Layers, and where each lives: working memory is the session's own history and what turns/one.py holds for it; the core profile is
profile.py; facts are memory_items; episodes are conversation_notes. Whether Vox learns by itself is the person's setting
(memory_store/noticed.py): off, by asking, or by keeping. Only with the switch on (VOXSCRIBE_SHARED_MEMORY, and one Vox with
it), in the personal product. No remembered word goes to a log, an event or a trace.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.local import assembled
from app.local.memory_store import jobs, known, profile, service
from app.local.memory_store import recall as recalling
from app.local.memory_store import records as r
from app.local.memory_store import store as stores
from app.local.memory_store import voice as said
from app.local.memory_store.noticed import Noticed
from app.local.memory_store.store import MemoryStore
from app.local.notes.store import Notes
from app.local.projects import conversation_notes, noticing
from app.local.turns import one

log = logging.getLogger("app.local.memory")

EPISODES = 3
ABOUTS = ("preference", "person", "goal", "fact", "constraint", "event")
_GOAL = re.compile(r"\b(?:want to|would like to|plan(?:ning)? to|hop(?:e|ing) to|aim(?:ing)? to|trying to|goal|saving for|training for|learning)\b", re.I)
_CONSTRAINT = re.compile(r"\b(?:never|can't|cannot|must not|mustn't|allergic|not allowed|no later than|at the latest|only (?:on|after|before|when)|don't (?:eat|drink|call|book))\b", re.I)
_EVENT = re.compile(r"\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)days?|today|tomorrow|tonight|next (?:week|month|year)|birthday|anniversary|appointment|interview|"
                    r"wedding|flight|trip|(?:january|february|march|april|may|june|july|august|september|october|november|december) \d{1,2})\b", re.I)

on = profile.on


@dataclass(frozen=True)
class SessionContext:
    profile_text: str = ""
    profile_version: int = 0
    recent_episodes: tuple[str, ...] = ()
    recent_turns: tuple[dict, ...] = ()


@dataclass(frozen=True)
class MemoryHit:
    id: str
    kind: str
    content: str
    score: float            # by its place among what was found: 1.0 for the best
    source: str
    as_of: datetime


@dataclass(frozen=True)
class RecallResult:
    items: tuple[MemoryHit, ...] = ()
    timed_out: bool = False
    latency_ms: int = 0


@dataclass(frozen=True)
class ForgetResult:
    removed: tuple[str, ...] = ()
    candidates: tuple[MemoryHit, ...] = ()
    needs_confirmation: bool = False


@dataclass(frozen=True)
class Turn:
    text: str
    said: str
    model: str = ""
    turn_id: str | None = None
    wanted: bool = True


def about_of(item: r.Item) -> str:
    """What kind of thing an item is, by its words. A rule that is wrong puts a true sentence under the wrong heading."""
    text = " ".join((item.content or "").replace("’", "'").split())
    group = known.group_of(item)
    if group == known.PEOPLE:
        return "person"
    for kind, rule in (("constraint", _CONSTRAINT), ("goal", _GOAL), ("event", _EVENT)):
        if rule.search(text):
            return kind
    return "preference" if group == known.PREFERENCES else "fact"


def _hit(item: r.Item, place: int) -> MemoryHit:
    return MemoryHit(id=item.id, kind=about_of(item), content=item.content, score=round(max(0.1, 1.0 - 0.1 * place), 2),
                     source=item.source_kind, as_of=item.valid_from)


async def open_session(app, session_id: str, modality: str) -> SessionContext:
    """Never raises. With nothing readable it is empty, and the session begins anyway."""
    if not on(app):
        return SessionContext()
    held = await profile.get(app)
    episodes: tuple[str, ...] = ()
    turns: tuple[dict, ...] = ()
    try:
        episodes = tuple(n.note for n in await Notes.for_app(app).lately() if n.note)[:EPISODES]
        if modality == assembled.VOICE:
            turns = tuple((await one.session(app, session_id)).known.earlier())
        else:
            turns = tuple((await assembled.assemble(app, modality, recent_min=assembled.RECENT_MIN, but=session_id)).earlier())
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("memory: a session opened with less error=%s", type(exc).__name__)
    return SessionContext(profile_text=held.block(modality) if held else "", profile_version=held.version if held else 0,
                          recent_episodes=episodes, recent_turns=turns)


async def recall(app, session_id: str, query: str, k: int = 5, budget_ms: int = 100) -> RecallResult:
    """What the person stated that fits `query`, best first, within `budget_ms`. Never raises: past the time, and with the store
    away, it is empty and says which."""
    if not on(app):
        return RecallResult()
    started, found, late = time.monotonic(), [], False
    try:
        async with asyncio.timeout(budget_ms / 1000):
            store = MemoryStore.for_app(app)
            words = [w for w in await store.lexemes(query) if w not in recalling.COMMON]
            embedded = await service.embedded_question(app, query)
            found = await store.stated(words, **embedded, least=recalling.MIN_SIMILARITY, limit=k)
    except TimeoutError:
        late = True
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("memory: nothing recalled error=%s", type(exc).__name__)
    took = int((time.monotonic() - started) * 1000)
    log.info("memory: recall items=%d timed_out=%s ms=%d", len(found), late, took)
    profile.used_soon(app, [i.id for i in found])
    return RecallResult(items=tuple(_hit(i, n) for n, i in enumerate(found)), timed_out=late, latency_ms=took)


def record_turn(app, session_id: str, turn: Turn) -> None:
    """Handed over and nothing more: the row is written beside the turn."""
    one.keep_later(app, session_id, turn.text, turn.said, turn.model, wanted=turn.wanted, turn=turn.turn_id)


async def remember(app, content: str, kind: str | None = None, source_turn_id: str | None = None) -> r.Item:
    """Said or written outright. Saved when this returns. Raises MemoryRefused (records.py). `kind` is not kept: what an item is
    about is read from its words (about_of), so that a correction changes it too."""
    what = " ".join(content.split())
    subject, predicate = said.fact_of(what)
    return await service.remember(app, r.NewItem(
        scope=r.PERSON, type=r.SEMANTIC, content=what[:1].upper() + what[1:], subject=subject, predicate=predicate,
        source_kind=r.SOURCE_TURN if source_turn_id else r.OWNER, source_ref=source_turn_id))


async def forget(app, *, item_id: str | None = None, query: str | None = None, confirmed: bool = False) -> ForgetResult:
    """One item, now. By words: what holds them all is shown, and removed only when `confirmed`."""
    store = MemoryStore.for_app(app)
    if item_id is not None:
        return ForgetResult(removed=(item_id,) if await store.delete(item_id) else ())
    found = [i for i in await store.items(q=(query or "").strip() or None, limit=5) if i.scope in (r.PERSON, r.TENANT)] if (query or "").strip() else []
    if not confirmed:
        return ForgetResult(candidates=tuple(_hit(i, n) for n, i in enumerate(found)), needs_confirmation=bool(found))
    return ForgetResult(removed=tuple([i.id for i in found if await store.delete(i.id)]))


async def update(app, item_id: str, content: str) -> r.Item | None:
    return await MemoryStore.for_app(app).correct(item_id, content)


async def close_session(app, session_id: str) -> None:
    one.closed(app, session_id)


# ── as the engine starts ─────────────────────────────────────────────────────

_TASKS: set[asyncio.Task] = set()


def _forgotten(item: r.Item) -> None:
    """The notes of conversations that held it go with it (VOX-AGT-024 item 12). Beside whatever forgot it."""
    if not _APPS or not item.content:
        return
    try:
        task = asyncio.get_running_loop().create_task(_without(_APPS[0], item.content), name="memory-notes")
    except RuntimeError:
        return
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _without(app, content: str) -> None:
    try:
        words = [w for w in await MemoryStore.for_app(app).lexemes(content) if w not in recalling.COMMON]
        from app.local.ask.store import AskStore

        await AskStore(app.state.store.pool).leave_out(words)       # and what was said a moment ago no longer brings it back
        assembled.wrote(app)
        gone = await Notes.for_app(app).without(words)
        log.info("memory: notes that held a forgotten item notes=%d", gone)
    except Exception as exc:  # noqa: BLE001 - the item itself is gone; said so that it is seen
        log.warning("memory: notes were not looked through after a forgetting error=%s", type(exc).__name__)


async def _purge(app, _payload: dict) -> None:
    """Once a day while the person set a number of days: what Vox kept by itself longer ago than that is forgotten."""
    store = Noticed.for_app(app)
    _mode, days = await store.mode()
    if not days:
        return
    for item_id in await store.outlived(days):
        await store.delete(item_id)
    await purge_daily(app, tomorrow=True)


async def purge_daily(app, *, tomorrow: bool = False) -> None:
    day = (datetime.now(UTC) + timedelta(days=1 if tomorrow else 0)).date().isoformat()
    await jobs.put(app, "purge", key=f"purge:{day}", after_s=86400 if tomorrow else 0)


_APPS: list = []


def start(app) -> None:
    """Holds the profile ready from now on and does what memory owes. Nothing when the switch is off."""
    if not bool(getattr(getattr(app.state, "settings", None), "shared_memory", False)):
        return
    _APPS[:] = [app]
    profile.start(app)
    stores.FORGOTTEN.append(_forgotten)
    # A conversation that just ended counts as over: the rounds are asked as of the moment when it will have been quiet long enough.
    jobs.handler("summarize", lambda app, _p: conversation_notes.round_for_tenant(app, now=datetime.now(UTC) + conversation_notes.QUIET))
    jobs.handler("extract", lambda app, _p: noticing.round_for_tenant(app, now=datetime.now(UTC) + noticing.QUIET))
    jobs.handler("purge", _purge)
    app.state.memory_worker = jobs.Worker(app)
    log.info("memory: shared memory is on")


async def stop(app) -> None:
    app.state.memory_worker = None
    if _forgotten in stores.FORGOTTEN:
        stores.FORGOTTEN.remove(_forgotten)
    profile.stop()
    _APPS.clear()
