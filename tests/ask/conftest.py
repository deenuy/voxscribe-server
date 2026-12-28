"""An engine with made-up recordings, documents and books, and models that say what a test wrote down for them."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest

from app.local.agents.models import ModelFailed
from app.local.ask import graph
from app.local.ask.state import Coverage, FollowUps, PartSeen, Plan, Verdict, Verdicts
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


class Script:
    """Models that answer from a script. `reflects` says which parts are not covered; the others are, by passage 1. `writes` are the drafts in their order, `sees` every call with its texts. A
    check says yes to everything unless `verdict` says otherwise."""

    writer = checker = "gemma4:12b"
    offline = False

    def __init__(self, plan_: Plan | Exception | None = None, *, reflects=(), writes=("It is so [1].",), verdict=None, suggests=()) -> None:
        self.plan, self.reflects, self.writes, self.verdict = plan_, list(reflects), list(writes), verdict or (lambda _text: (True, ""))
        self.suggests, self.sees, self.limits = list(suggests), [], []

    async def ask_json(self, purpose, shape, system, user, *, timeout_s, form=None):
        self.sees.append((purpose, system, user))
        self.limits.append((purpose, timeout_s))
        if purpose == "verify":
            claims = [line for line in user.split("Claims:\n")[1].splitlines() if line.startswith("claim ")]
            out = []
            for line in claims:
                head, _, text = line.partition(": ")
                ok, why = self.verdict(text)
                out.append(Verdict(claim=int(head.removeprefix("claim ")), supported=ok, reason=why))
            return Verdicts(verdicts=out)
        said = {"plan": lambda: self.plan, "suggest": lambda: FollowUps(questions=self.suggests),
                "reflect": lambda: self._reflected(user)}[purpose]()
        if isinstance(said, Exception):
            raise said
        return said

    def _reflected(self, user):
        said = self.reflects.pop(0) if self.reflects else {}
        if isinstance(said, (Exception, Coverage)):
            return said
        asked = [int(line.split(":")[0].removeprefix("part ")) for line in user.split("Parts:\n")[1].splitlines()]
        return Coverage(parts=[said.get(n) or PartSeen(part=n, covered=True, passages=[1]) for n in asked])

    async def stream_text(self, purpose, system, user, *, timeout_s):
        self.sees.append((purpose, system, user))
        self.limits.append((purpose, timeout_s))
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
