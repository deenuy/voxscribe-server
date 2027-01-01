"""What the person told VoxScribe about themselves, beside what a question outside a project finds. Inside a project its own
memory brings that along (tools/recall_project_memory.py).

It is begun with the other searches and nobody waits for it: what it has when they are done is taken. First come the items
that share words with the question, and then, when the embedding is there, those that are near in meaning. No model is
asked. Only what the person stated or confirmed is read, so no proposal, nothing that waits for a yes and no project's item.
"""
from __future__ import annotations

import asyncio
import logging
import re

from app.local.ask.survey import Survey
from app.local.ask.tools import TOOLS
from app.local.ask.tools.base import Look
from app.local.ask.tools.recall_memory import place
from app.local.counting import form
from app.local.memory_store.recall import COMMON, MIN_SIMILARITY
from app.local.memory_store.service import embedded_question
from app.local.memory_store.store import MemoryStore

log = logging.getLogger("app.local.ask.person")

TOOL = "recall_memory"
MOST = 3
MARK = "person"                     # the value of `beside`: these places are never what makes a search enough
SHARE, SHARE_OF_OTHERS = 1 / 3, 1 / 2       # of the question's telling words

_SELF = re.compile(r"\b(?:i|i'm|i've|i'd|my|mine|me|myself|we|our|us)\b", re.IGNORECASE)


class AboutThePerson:
    """One look. `take` gives what was found until then and ends it."""

    def __init__(self, look: Look, question: str) -> None:
        self._found: list[dict] = []
        self._task = asyncio.create_task(self._run(look, question))

    def cancel(self) -> None:
        self._task.cancel()

    @property
    def done(self) -> bool:
        return self._task.done()

    def take(self) -> list[dict]:
        self._task.cancel()
        return self._found

    async def _run(self, look: Look, question: str) -> None:
        store, theirs = MemoryStore.for_app(look.app), _SELF.search(question.replace("’", "'")) is not None
        # Near in meaning is enough only when they ask about themselves: a question about the world is near to too much.
        embedding = asyncio.create_task(embedded_question(look.app, question)) if theirs else None
        try:
            words = [w for w in await store.lexemes(question) if w not in COMMON]
            share = SHARE if theirs else SHARE_OF_OTHERS
            self._keep(await store.stated(words, share=share, limit=MOST))
            if embedding is not None and (near := await embedding):
                self._keep(await store.stated(words, share=share, **near, least=MIN_SIMILARITY, limit=MOST))
        except Exception as exc:  # noqa: BLE001 - nobody waits for this task, and a trace of it could hold their words
            log.warning("ask: what the person told was not read error=%s", type(exc).__name__)
        finally:
            if embedding is not None:
                embedding.cancel()

    def _keep(self, items) -> None:
        self._found = [place(i) | {"beside": MARK} for i in items]


def begin(look: Look, survey: Survey, question: str) -> AboutThePerson | None:
    """None where it has no place: in a project, when Memory is off or was not chosen, and when a book is asked for."""
    if look.project is not None or TOOL not in survey.usable() or any(s.id == "book_library" for s in survey.named(question)):
        return None
    return AboutThePerson(look, question)


def step(found: list[dict]) -> dict:
    """What the page says of it, only when something was found."""
    text = f"From what you told VoxScribe: {len(found)} {form(len(found), 'thing')}"
    return {"text": text, "tool": TOOL, "doing": TOOLS[TOOL].doing, "query": "", "found": len(found),
            "places": [{"kind": e["kind"], "title": e["title"]} for e in found]}
