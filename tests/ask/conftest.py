"""An engine with made-up recordings, documents and books, and models that say what a test wrote down for them."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest

from app.local.agents.models import ModelFailed
from app.local.ask import graph, nodes, rules
from app.local.ask.models import TASK
from app.local.ask.state import PartSeen, Plan
from app.local.ask.tools.base import Call
from app.local.connectors import executor
from tests import test_tenancy
from tests.connectors.library_service import LibraryService
from tests.test_client_turns import engine

keys, tenant_engine = test_tenancy.keys, test_tenancy.tenant_engine


def call(tool: str, query: str = "", why: str = "look", **more) -> Call:
    return Call(tool=tool, query=query, why=why, **more)


def plan(*calls: Call, question: str = "", simple: bool = False, parts: list[str] | None = None, **more) -> Plan:
    return Plan(question=question or "the question", simple=simple, parts=parts or ["a part"], calls=list(calls), **more)


def lacks(*searches: tuple[int, str], tool: str = "search_passages") -> dict[int, PartSeen]:
    """A reflection in which these parts (counted from 1) are not covered, each with the words to look for."""
    return {part: PartSeen(part=part, covered=False, search=words, tool=tool) for part, words in searches}


# Whether the plan that is under way is a simple one: its one part then counts as covered. Kept beside the engine's own
# module, because pytest loads this file under a second name.
SIMPLE = nodes.__dict__.setdefault("_simple_in_a_test", {})


@pytest.fixture
def a_model_plans(monkeypatch):
    """What code can tell by itself is left to the script, so that a test can say what a plan and a reflection hold."""
    monkeypatch.setattr(rules, "parts", lambda _text: None)
    monkeypatch.setattr(rules, "lists", lambda _text: None)
    monkeypatch.setattr(rules, "records", lambda _text: None)
    monkeypatch.setattr(nodes, "_has_its_words", lambda _part, _evidence: [1] if SIMPLE.get("now") else [])
    monkeypatch.setattr(nodes, "begin_early", lambda *_: None)


class Script:
    """Models that answer from a script, in the lines a model writes. `reflects` says which parts are not covered; the
    others are, by passage 1. `writes` are the drafts in their order, `sees` every call with its texts. A check says yes
    to everything unless `verdict` says otherwise."""

    writer = checker = "gemma4:12b"
    offline = False
    stopped_by_limit = False

    def __init__(self, plan_: Plan | Exception | None = None, *, reflects=(), writes=("It is so [1].",), verdict=None, suggests=()) -> None:
        self.plan, self.reflects, self.writes, self.verdict = plan_, list(reflects), list(writes), verdict or (lambda _text: (True, ""))
        self.suggests, self.sees, self.limits = list(suggests), [], []

    async def ask(self, purpose, task, *, passages="", timeout_s, most=400, patient=True):
        told, about = self._heard(purpose, task, passages, timeout_s)
        said = {"plan": self._planned, "suggest": lambda _a: "\n".join(self.suggests) or "NONE", "reflect": self._reflected, "verify": self._checked}[purpose](about)
        if isinstance(said, Exception):
            raise said
        return said

    def _heard(self, purpose, task, passages, timeout_s):
        told, _, about = task.partition(TASK)
        self.sees.append((purpose, told, f"{passages}\n{about}"))
        self.limits.append((purpose, timeout_s))
        return told, about

    def _planned(self, _about):
        p = self.plan
        SIMPLE["now"] = getattr(p, "simple", True)
        if isinstance(p, Exception) or p is None:
            return p or ModelFailed("unreachable")
        parts = [*p.parts[:len(p.calls) - 1], "; ".join(p.parts[len(p.calls) - 1:])] if len(p.parts) >= len(p.calls) else [*p.parts, *([p.parts[-1]] * 4)]
        lines = [f"{c.tool} | {c.query or ' '.join(str(x) for x in (c.document_id, c.start_page, c.end_page) if x)} | {parts[0] if p.simple else parts[n]}" for n, c in enumerate(p.calls)]
        return "\n".join([*lines, *(f"ELSEWHERE: {x}" for x in p.elsewhere), *(["CHANGE"] if p.changes else [])])

    def _checked(self, about):
        out = []
        for line in about.split("Claims:\n")[1].splitlines():
            n, _, text = line.partition(". ")
            ok, why = self.verdict(text)
            out.append(f"{n} yes" if ok else f"{n} no: {why}")
        return "\n".join(out)

    def _reflected(self, about):
        said = self.reflects.pop(0) if self.reflects else {}
        if isinstance(said, (Exception, str)):
            return said
        asked = [int(line.partition(".")[0]) for line in about.split("Parts:\n")[1].splitlines()]
        return "\n".join(f"{n} no: {said[n].search}" if n in said else f"{n} yes 1" for n in asked)

    async def stream(self, purpose, task, *, passages="", timeout_s, **_):
        self._heard(purpose, task, passages, timeout_s)
        draft = self.writes.pop(0)
        for word in draft if isinstance(draft, (list, tuple)) else draft.split(" "):
            if isinstance(word, Exception):
                raise word
            yield word if isinstance(draft, (list, tuple)) else word + " "

    def saw(self, purpose: str) -> list[str]:
        return [f"{system}\n{user}" for p, system, user in self.sees if p == purpose]


SLOW = ModelFailed("timed_out")


@pytest.fixture
async def running(throwaway_schema, monkeypatch):
    monkeypatch.setattr(executor, "FIRST_CHECK_S", 30)
    async with engine(throwaway_schema) as (app, http):
        yield app, http


@pytest.fixture
def library(running):
    """library(behaviour) -> the pretend library connector, attached to the running engine until the test ends."""
    made = []

    def start(behaviour: str = "plain", *, passages: list[dict] | None = None, **options) -> LibraryService:
        service = LibraryService(behaviour).__enter__()
        made.append(service)
        service.attach(running[0], **options)
        if passages is not None:
            real = service._look_up
            service.queries = []

            def look_up(name, args):
                if name != "bookhound_search_passages":
                    return real(name, args)
                service.queries.append(args)
                rows = [p for p in passages if p.get("for", "") in args["query"]]
                return {"passages": [{k: v for k, v in p.items() if k != "for"} for p in rows][:args["limit"]], "next_offset": None}
            service._look_up = look_up
        return service

    yield start
    for service in made:
        service.__exit__()


def book_passage(n: int, text: str = "", *, title: str = "Tides", section: str = "", **more) -> dict:
    return {"document_id": 7, "title": title, "page": n, "section": section, "text": text or f"Fact number {n} about the harbour and its boats.",
            "text_truncated": False, "words_matched": [], **more}


async def do(app, sql: str, *params) -> None:
    async with app.state.store.pool.connection() as conn:
        await conn.execute(sql, params)
        await conn.commit()


async def fetch(app, sql: str, *params) -> list[tuple]:
    async with app.state.store.pool.connection() as conn:
        return await (await conn.execute(sql, params)).fetchall()


async def recording(app, title: str, *lines: str, summary: str = "", origin: str = "recorded") -> str:
    key = str(uuid.uuid4())
    await do(app, "INSERT INTO meetings (id, title, status, started_at, origin) VALUES (%s, %s, 'done', %s, %s)", key, title, datetime(2026, 12, 1, 9, tzinfo=UTC), origin)
    for n, line in enumerate(lines):
        await do(app, "INSERT INTO transcript_segments (id, meeting_id, start_ms, end_ms, source, speaker, text, state) VALUES (%s, %s, %s, %s, 'mic', 'Ana', %s, 'stable')",
                 f"{key}-{n}", key, n * 100_000, n * 100_000 + 4000, line)
    if summary:
        await do(app, "INSERT INTO summaries (meeting_id, status, overview, details) VALUES (%s, 'ready', %s, '[]')", key, summary)
    return key


async def document(app, name: str, *texts: str) -> str:
    key = str(uuid.uuid4())
    await do(app, "INSERT INTO sources (id, kind, uri, name, status, chunk_count) VALUES (%s, 'file', %s, %s, 'ready', %s)", key, f"file://{key}", name, len(texts))
    for n, text in enumerate(texts):
        await do(app, "INSERT INTO source_chunks (id, source_id, ordinal, text, locator) VALUES (%s, %s, %s, %s, %s)", f"{key}#{n}", key, n, text, f"p. {n + 1}")
    return key


async def asked(app, text: str, models=None, **more) -> tuple[dict, list[dict]]:
    """(the stored result, every event)."""
    events: list[dict] = []
    result = await graph.ask(app, graph.Question(text, **more), events.append, models=models)
    return result, events


def frames(body: str) -> list[dict]:
    return [json.loads(line[6:]) for block in body.split("\n\n") for line in block.split("\n") if line.startswith("data: ")]
