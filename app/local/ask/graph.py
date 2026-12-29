"""The research agent, as a LangGraph state machine.

    plan -> act -> reflect -> write -> verify -> (saved and shown) -> suggest
             ^________|         ^________|
          (at most 2 extra rounds)  (at most 1 revision)

The answer is saved as soon as it is checked. Follow-up questions come after that, so a reader who leaves, or a model
that fails, costs only the suggestions. The path is fixed and only the content of each step is up to the model. That
keeps cost bounded and lets every step be tested alone.

Copied from Bookhound's agent/graph.py (Apache License 2.0, see app/local/ask/__init__.py). Here the library is reached
only through app/local/graph_library.py, with no checkpointer and no hosted tracing; the steps say what they do through
a function of ours; and the models have what is left of the time.
"""
from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from app.local import graph_library
from app.local.ask import files, nodes, person, remember, rules
from app.local.ask import project as projects
from app.local.ask.claims import split_claims
from app.local.ask.models import Models
from app.local.ask.nodes import MAX_SECONDS, Desk, sources_of
from app.local.ask.state import State
from app.local.ask.store import AskStore
from app.local.ask.survey import Source, Survey, survey
from app.local.ask.tools import TOOLS
from app.local.ask.tools.base import Look
from app.local.context import device_zone, zone
from app.local.graph_library import STOP
from app.local.memory_store import uses
from app.local.observability import trace as traces
from app.local.tools import builtin, listing

MAX_ROUNDS = 2      # extra research rounds after the first
MAX_REVISIONS = 1
MAX_STEPS = 20
REVISE_S = 45       # with less than this left a second draft would not be finished and checked
log = logging.getLogger("app.local.ask")

EDGES = {"plan": ("act",), "act": ("reflect", "write"), "reflect": ("act", "write"), "write": ("verify",),
         "verify": ("write", "suggest"), "suggest": ()}


def _late(s: State) -> bool:
    return time.monotonic() - s["started"] > MAX_SECONDS - nodes.WRITE_S - nodes.CHECK_S


def after_act(s: State) -> str:
    judged = len({*s["judged"], *s["dry"]}) >= len(s["parts"])      # every part was looked at, and searched for once more where it had to be
    enough = judged or s["simple"] and any(e.get("beside") != person.MARK for e in s["evidence"])
    # With no place free a search could find nothing that is used, so it is not asked what is missing either.
    return "write" if enough or s.get("fixed") is not None or s["rounds"] > MAX_ROUNDS or nodes.free(s) < 1 or _late(s) else "reflect"


def after_reflect(s: State) -> str:
    return "act" if s["calls"] and s["rounds"] <= MAX_ROUNDS and not _late(s) else "write"


def after_verify(s: State, *, offline: bool) -> str:
    """Asked twice for each check, by the graph and by the step that saves, so it reads the time of the check and never the clock."""
    c, late = s["checks"], s["checked"] - s["started"] > MAX_SECONDS - REVISE_S
    if c["unsupported"] and s["revisions"] <= MAX_REVISIONS and not offline and not late and not s.get("cut"):
        return "write"
    # Late or not, the answer is on the screen by now, so the suggestions keep nobody waiting.
    return "suggest" if c["answered"] and not offline and not s.get("rule") else STOP


def build(desk: Desk, save: Callable):
    """The graph for one question. `save(state)` is called once, as soon as the answer is checked."""
    offline = desk.models.offline

    def after(s: State) -> str:
        at = s.get("at")
        if at is None:
            return "plan"
        return {"plan": lambda _: "act", "act": after_act, "reflect": after_reflect, "write": lambda _: "verify",
                "verify": lambda s: after_verify(s, offline=offline), "suggest": lambda _: STOP}[at](s)

    def bound(name: str):
        step = nodes.traced(name, nodes.STEPS[name])

        async def node(s: State) -> State:
            changed = await step(desk, s)
            if name == "verify" and after_verify({**s, **changed}, offline=offline) != "write":
                await save({**s, **changed})
            return changed
        return node

    return graph_library.compiled(State, {name: bound(name) for name in EDGES}, EDGES, after)


@dataclass(frozen=True)
class Question:
    text: str
    thread: str | None = None           # a conversation it goes on with
    sources: tuple[str, ...] = ()       # what the person narrowed to; empty: everything that is connected
    project: str | None = None          # the project it is asked in
    files: tuple[str, ...] = ()         # sources that were added to it: looked in first (files.py)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))


def only_a_list(question: Question) -> Survey | None:
    """For a question that one list answers whole, only that tool matters. Its own call says whether it can be used, and
    nothing else is asked how it does. Held to its project a question looks at no list of the person's."""
    if projects.ONLY in question.sources or question.files:
        return None
    wanted = rules.lists(question.text) or rules.records(question.text)
    if wanted is None or not wanted.whole:
        return None
    source = TOOLS[wanted.call.tool].source
    known = next((t for t in builtin.TOOLS.values() if t.id == source), None)
    return None if known is None or question.sources and source not in question.sources else Survey((Source(source, known.name, listing.READY),))


async def ask(app, question: Question, emit: Callable[[dict], None] = lambda _: None, *, models: Models | None = None) -> dict:
    """Runs the graph, streams progress through `emit`, stores the run and returns it."""
    store, start, steps, result = AskStore(app.state.store.pool), time.monotonic(), [], {}
    rid = question.id
    thread, inside = await store.begin(rid, question.text, question.thread, (*question.sources, *(files.MARK + f for f in question.files)), question.project)
    project = await projects.find(app.state.store.pool, inside) if inside else None
    emit({"type": "started", "id": rid, "threadId": thread})
    async with traces.job(app, "ask", of=rid):
        now = datetime.now(UTC).astimezone(zone(device_zone(app.state.settings)))
        # What the person asks to have remembered or forgotten is done first, by rule. The rest is the question.
        asks, kept = await remember.first(app, project, thread, question.text)
        look = Look(app, asks or question.text, thread, now, only=frozenset(question.sources), project=project, files=question.files)
        waiting: list[dict] = []        # steps that come after the answer was stored

        def say(event: dict) -> None:
            if event["type"] == "step":
                event = {**event, "ms": int((time.monotonic() - start) * 1000)}
                (waiting if result else steps).append(event)
            emit(event)

        for done in kept:
            say({"type": "step", "name": "remember", "text": done.line})
        if asks:
            emit({"type": "doing", "text": "Looking at what is connected"})
        known = Survey(()) if not asks else only_a_list(replace(question, text=asks)) or await survey(app, question.sources, in_project=project is not None, with_files=bool(question.files))
        desk = Desk(models or Models(app), look, known, say)

        async def save(state: State) -> None:
            ms, answer = int((time.monotonic() - start) * 1000), state["answer"]
            cited = {r for c in split_claims(answer) for r in c["refs"]}
            sources = [x | {"cited": x["n"] in cited} for x in sources_of(state["evidence"])]
            result.update(id=rid, threadId=thread, question=question.text, answer=answer, sources=sources, steps=list(steps),
                          projectId=project.id if project else None, checks=state["checks"], gaps=state.get("gaps", []) if state["checks"]["answered"] else [], notices=[n.as_dict() for n in desk.notices.values()], ms=ms)
            await store.save(rid, result, desk.models.writer)
            remembered = [x for x in sources if x["kind"] in ("memory", "project_memory")]
            used = tuple(x["ref"]["itemId"] for x in remembered if x["cited"])
            await uses.note(app.state.store.pool, uses.Use(uses.CITED if used else uses.KEPT, thread, run_id=rid, found=len(remembered), item_ids=used,
                                                           kept_ids=tuple(done.item for done in kept if done.item)))
            log.info("ask: finished run=%s ms=%d steps=%d places=%d outcome=%s", rid, ms, len(steps), len(sources),
                     "answered" if state["checks"]["answered"] else "declined")
            emit({"type": "done", **result})

        if not asks:                    # there is nothing to look up: what happened is the answer
            await save({"answer": " ".join(dict.fromkeys(done.line for done in kept)), "evidence": [], "checks": {"answered": False, "claims": 0, "unsupported": []}})
            return result
        first = {"question": asks, "history": await store.history(thread, before=rid), "started": start}
        try:
            await graph_library.walk(build(desk, save), first, max_steps=MAX_STEPS)
        finally:
            nodes.end_early(desk)
        if waiting:
            await store.add_steps(rid, waiting)
    return result
