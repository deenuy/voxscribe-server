"""An engine whose models are made up. Every text in these tests has the marker in it, and no record may."""
from __future__ import annotations

import json

import httpx
import pytest

from app.local import llm_adapter
from app.local.usage import meter, store
from tests import test_tenancy
from tests.conftest import make_app
from tests.test_client_turns import engine

keys, tenant_engine = test_tenancy.keys, test_tenancy.tenant_engine

MARKER = "zebramarker"


class Pretend:
    """A model that writes, on the owner's own machine unless told otherwise. `says` is an answer, a list of
    answers in their order, or an exception."""

    def __init__(self, says="Fine.", *, name="ollama:gemma4:e4b", url="http://localhost:11434/api/generate") -> None:
        self.says, self.name, self.url, self.asked = says, name, url, 0

    def stream(self, system, prompt, max_tokens=2048):
        self.asked += 1
        says = self.says.pop(0) if isinstance(self.says, list) else self.says
        if isinstance(says, Exception):
            raise says
        for word in (says if isinstance(says, str) else json.dumps(says)).split(" "):
            yield word + " "


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as (app, http):
        yield app, http


@pytest.fixture
async def app(throwaway_schema):
    """The app with its store and ledger, and nothing running on its own."""
    made = await make_app(throwaway_schema)
    yield made
    await made.state.store.close()


@pytest.fixture
def written():
    """written(app): every row of the ledger, the newest first."""
    async def rows(app) -> list[meter.Row]:
        await app.state.usage.flush()
        async with app.state.store.pool.connection() as conn:
            return await store.newest(conn, limit=200)
    return rows


@pytest.fixture
def server(monkeypatch):
    """The model server of the reply model: `lines` is what it streams, `error` what happens instead."""
    class Server:
        lines = [{"message": {"content": f"The {MARKER} is well. "}}, {"done": True, "prompt_eval_count": 812, "eval_count": 5}]
        error: Exception | None = None
        status, asked = 200, 0

        async def answer(self, _request):
            self.asked += 1
            if self.error is not None:
                raise self.error
            return httpx.Response(self.status, content="\n".join(map(json.dumps, self.lines)))

    made, real = Server(), httpx.AsyncClient

    def client(**options):
        return real(**{**options, "transport": httpx.MockTransport(made.answer)})

    monkeypatch.setattr(llm_adapter.httpx, "AsyncClient", client)
    return made
