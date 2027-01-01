"""What this project remembers, with what the person said about themselves. Bounded (memory_store/records.py): at most 8
items, whatever is stored. What VoxScribe worked out by itself says so in its place, and the writer reads that too."""
import asyncio
import logging

import psycopg
from psycopg_pool import PoolTimeout

from app.local.ask import own
from app.local.ask.project import NOT_CONFIRMED, ONLY
from app.local.ask.tools.base import Call, Found, Look, Tool, passage
from app.local.counting import form
from app.local.memory_store import records as r
from app.local.memory_store.projects import ProjectMemory
from app.local.memory_store.service import embedded_question
from app.local.observability import trace as traces
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.ask.tools.project_memory")

PERSONAL, MOST_S = "personal", 3.0
_KIND = {r.FACT: "Fact", r.DECISION: "Decision", r.PREFERENCE: "Preference", r.QUESTION: "Open question"}


def _place(item: r.Item) -> dict:
    inferred = item.trust == r.AGENT_INFERRED
    if item.scope != r.PROJECT:
        return passage("memory", "memory", item.id, f"Remembered on {own.day(item.created_at)}", f"The person asked to remember: {item.content}",
                       itemId=item.id, toolId="memory")
    lead = ("Still open: " if item.kind == r.QUESTION else f"Noted from an earlier session, {NOT_CONFIRMED}: " if inferred else "The person said: ")
    return passage("project_memory", ONLY, item.id, f"Project memory, {own.day(item.created_at)}", lead + item.content,
                   section=_KIND[item.kind] + (", not confirmed" if inferred else ""), itemId=item.id, projectId=item.project_id, inferred=inferred, open=item.kind == r.QUESTION)


async def run(c: Call, look: Look) -> Found:
    """Read by the store itself and not as the tool `memory.recall`, which belongs to the assistant's conversations. The store
    leaves its event. A memory that does not answer costs the answer nothing but the items."""
    question, project, began = look.question, look.project, traces.now_ms()
    own_too = ONLY not in look.only and product_mode(look.app) == PERSONAL
    try:
        async with asyncio.timeout(MOST_S):
            items = await ProjectMemory.for_app(look.app).recall_in(project.id, question, **await embedded_question(look.app, question), own=own_too)
    except (psycopg.OperationalError, PoolTimeout, TimeoutError) as exc:
        log.warning("ask: the memory of a project was not read error=%s", type(exc).__name__)
        return [], "From this project's memory: it could not be read now"
    if (trace := traces.current()) is not None:
        trace.add("memory", since_ms=began, items=len(items), of="project")
    here = sum(i.scope == r.PROJECT for i in items)
    said = f"From this project's memory: {here or 'no'} {form(here, 'item')}"
    return [_place(i) | {"beside": True} for i in items], said + (f", and {len(items) - here} about you" if len(items) > here else "")


TOOL = Tool("recall_project_memory", "look up what is remembered about this project: its facts, decisions, preferences and open questions", run, ONLY,
            "Looking at what this project remembers", beside=r.MAX_ITEMS)
