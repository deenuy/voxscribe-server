from __future__ import annotations

import uuid

import httpx
import pytest

from app.local.config import Config
from app.local.egress import gate
from tests.conftest import make_app
from tests.testdb import TEST_DATABASE_URL


@pytest.fixture
async def app(throwaway_schema, tmp_path):
    """The app with its store and the book of what leaves, and nothing running on its own."""
    made = await make_app(throwaway_schema, settings=Config(database_url=TEST_DATABASE_URL, data_dir=str(tmp_path), providers="fake", egress_log=True))
    assert gate.book() is not None
    yield made
    await gate.book().settle()
    gate.use(None)
    await made.state.store.close()


@pytest.fixture
def rows(app):
    """rows(where, ...): what stands in the book, the oldest first, once everything is written."""
    async def read(where: str = "true", *params) -> list[dict]:
        if gate.book() is not None:
            await gate.book().settle()
        async with app.state.store.pool.connection() as conn:
            cur = await conn.execute(f"SELECT * FROM egress_log WHERE {where} ORDER BY at, id", params)
            return [dict(zip((c.name for c in cur.description), row, strict=True)) for row in await cur.fetchall()]
    return read


@pytest.fixture
def do(app):
    async def run(sql: str, *params) -> None:
        async with app.state.store.pool.connection() as conn:
            await conn.execute(sql, params)
            await conn.commit()
    return run


@pytest.fixture
def conversation(do):
    """A spoken conversation with one turn, and a typed one with one question: their identifiers."""
    async def make() -> dict[str, str]:
        known = {"meeting": str(uuid.uuid4()), "turn": str(uuid.uuid4()), "ask": str(uuid.uuid4())}
        await do("INSERT INTO meetings (id, title, status, origin) VALUES (%s, 'Conversation', 'done', 'wake')", known["meeting"])
        await do("INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at) VALUES (%s, %s, 1, 'When does the lantern market open?', '2026-05-01T10:00:00Z')", known["turn"], known["meeting"])
        await do("INSERT INTO ask_runs (id, thread_id, question) VALUES (%s, %s, 'How tall is the lighthouse?')", known["ask"], known["ask"])
        return known
    return make


@pytest.fixture
def answers(monkeypatch):
    """answers(module, reply): what `module` sends ends here. Returns the requests that arrived."""
    def put(module, reply=None, name: str = "TRANSPORT") -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return reply(request) if callable(reply) else httpx.Response(200, json=reply if reply is not None else {})
        monkeypatch.setattr(module, name, httpx.MockTransport(answer))
        return seen
    return put
