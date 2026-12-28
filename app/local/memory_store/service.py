"""What the rest of the engine calls to remember and to recall (VOX-AGT-013).

    read_for_role(app, run_id=, agent=, question=)     what one model call of a run may be given
    write_from_run(app, run_id=, agent=, content=...)  something a run keeps
    remember(app, item)                                the same without a run: scan, store, embed

The two for runs also write the run's journal record, which refers to the memory event, and its
marks: `tainted` after an untrusted item, `private_read` after one that came from the person's mail,
calendar, reminders or books. With the memory store not answering, a read gives nothing and a write
keeps nothing, the journal says `unavailable`, and the run goes on.

Embeddings are made after the write, in a task of their own. With the model server down the item is
found by its words, and upkeep.py makes the embedding later.
"""
from __future__ import annotations

import asyncio
import logging

import psycopg
from psycopg_pool import PoolTimeout

from app.local.agents import records as runs
from app.local.agents.store import AgentStore
from app.local.memory_store import records as r
from app.local.memory_store.scan import scan
from app.local.memory_store.store import MemoryStore
from app.local.observability import trace as traces
from app.local.usage.features import doing

log = logging.getLogger("app.local.memory.service")

EMBED_DIM = 768                     # the column's (migration 032)
QUESTION_TIMEOUT_S = 0.5            # past it the question is answered by words
WRITE_TIMEOUT_S = 60.0
_BATCH = 16

_DOWN = (psycopg.OperationalError, PoolTimeout, TimeoutError)


async def read_for_role(app, *, run_id: str, agent: str, question: str) -> r.Recall:
    """The pinned blocks and the remembered items for one model call of `agent` in this run, within
    the constant caps (records.py). `untrusted` items go before the model only in the marked block."""
    store = AgentStore.for_app(app)
    run = await store.run(run_id)
    if run is None:
        raise runs.NotAllowed("run_missing")
    began = traces.now_ms()
    try:
        found = await MemoryStore.for_app(app).recall(
            r.Reader(agent=agent, session_id=run.session_id), question,
            **await embedded_question(app, question))
    except _DOWN as exc:
        log.warning("memory: read unavailable run=%s error=%s", run_id, type(exc).__name__)
        found = r.Recall(available=False)
    if (trace := traces.current()) is not None:
        trace.add("memory", since_ms=began, status="ok" if found.available else "unavailable", agent=agent, of="role",
                  items=len(found.trusted) + len(found.untrusted))
    await store.record_step(run_id, runs.Step(
        kind=runs.MEMORY, agent=agent, ref_kind="memory_event" if found.available else None,
        ref_id=found.event_id, outcome="read" if found.available else "unavailable"),
        tainted=bool(found.untrusted), private_read=found.private)
    return found


async def write_from_run(app, *, run_id: str, agent: str, content: str, source: str, type: str = r.EPISODIC,
                         scope: str = r.AGENT, subject: str | None = None, predicate: str | None = None,
                         source_ref: str | None = None) -> r.Item | None:
    """Keep something a run learned; None when the store does not answer. Raises MemoryRefused for
    what may not be kept.

    `source` is where the words came from, as engine code knows it: "turn" (the person's own words),
    "agent" (the role's conclusion) or the name of the tool that returned them ("mail.search"). It
    decides the trust, so it is not taken on faith: words that are not in the person's request are the
    role's, not the person's; a conclusion of a run that has read untrusted content is untrusted too;
    and nothing a role says after reading the library is kept, because it may be the book's text."""
    store = AgentStore.for_app(app)
    run = await store.run(run_id)
    if run is None:
        raise runs.NotAllowed("run_missing")
    kind = source.split(".", 1)[0]
    if kind == r.SOURCE_TURN and not _said(content, run.request):
        kind = r.SOURCE_AGENT
    try:
        if kind == r.SOURCE_AGENT:
            if await store.used_tool(run_id, f"{r.SOURCE_BOOKS}."):
                kind = r.SOURCE_BOOKS
            elif run.tainted:
                kind = r.SOURCE_DERIVED
        new = r.NewItem(scope=scope, type=type, content=content, source_kind=kind, source_ref=source_ref,
                        written_by=agent, subject=subject, predicate=predicate,
                        agent=agent if scope in (r.AGENT, r.SHARED) else None,
                        session_id=run.session_id if scope == r.SESSION else None)
        item, event_id = await _write(app, new)
    except _DOWN as exc:
        log.warning("memory: write unavailable run=%s error=%s", run_id, exc.__class__.__name__)
        await store.record_step(run_id, runs.Step(kind=runs.MEMORY, agent=agent, outcome="unavailable"))
        return None
    await store.record_step(run_id, runs.Step(kind=runs.MEMORY, agent=agent, ref_kind="memory_event",
                                              ref_id=event_id, outcome="write"))
    return item


async def remember(app, new: r.NewItem) -> r.Item:
    """Scan and store an item, then have its embedding made. Raises MemoryRefused."""
    return (await _write(app, new))[0]


async def _write(app, new: r.NewItem) -> tuple[r.Item, str]:
    found = scan(" ".join(filter(None, (new.subject, new.predicate, new.content))))
    item, event_id = await MemoryStore.for_app(app).write_with_event(new, flagged=found is not None)
    if found:
        log.info("memory: quarantined item=%s found=%s", item.id, found)
    embed_soon(app)
    return item, event_id


def _said(content: str, request: str) -> bool:
    return " ".join(content.split()).casefold() in " ".join(request.split()).casefold()


# ── embeddings ───────────────────────────────────────────────────────────────


def _in_background(app, work) -> None:
    """Run in a task that inherits the tenant's scope. The set keeps it: the event loop does not."""
    tasks = getattr(app.state, "memory_tasks", None)
    if tasks is None:
        tasks = app.state.memory_tasks = set()
    task = asyncio.create_task(work)
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def embed_soon(app) -> None:
    """Have the embeddings that are missing made, after this turn or request."""
    _in_background(app, embed_pending(app))


async def settle(app) -> None:
    """Wait for the embeddings under way."""
    await asyncio.gather(*getattr(app.state, "memory_tasks", ()), return_exceptions=True)


async def _embed(app, texts: list[str], timeout_s: float) -> list[list[float]] | None:
    """Vectors from the engine's own embedding model, or None when it does not give usable ones."""
    provider = app.state.providers["embedding_provider"]
    try:
        with doing("memory"):
            vectors = await asyncio.wait_for(asyncio.to_thread(provider.embed, texts), timeout_s)
    except Exception as exc:  # noqa: BLE001 - words find what embeddings would have
        log.warning("memory: no embedding, the model server failed error=%s", type(exc).__name__)
        return None
    if len(vectors) != len(texts) or any(len(v) != EMBED_DIM for v in vectors):
        log.warning("memory: no embedding, the model's vectors do not fit the store")
        return None
    return vectors


async def embedded_question(app, question: str) -> dict:
    """The question's vector and the model's name, as recall() and stated() take them; empty when the
    model does not answer in time."""
    vectors = await _embed(app, [question], QUESTION_TIMEOUT_S) if question.strip() else None
    return {} if vectors is None else {"vector": vectors[0], "model": app.state.providers["embedding_provider"].name}


async def embed_pending(app) -> int:
    """Embed every item of the tenant in scope that has no embedding of the model in use. Stops at the
    first failure; upkeep.py tries again."""
    store, model, done = MemoryStore.for_app(app), app.state.providers["embedding_provider"].name, 0
    try:
        while items := await store.unembedded(model, _BATCH):
            vectors = await _embed(app, [i.content for i in items], WRITE_TIMEOUT_S)
            if vectors is None:
                break
            for item, vector in zip(items, vectors, strict=True):
                await store.set_embedding(item, vector, model)
            done += len(items)
    except _DOWN as exc:
        log.warning("memory: embeddings not stored error=%s", type(exc).__name__)
    return done
