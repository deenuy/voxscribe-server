"""When nothing can be written down, nothing is looked up, and the person is told so at once: by voice and in the chat. The conversation goes on."""
from __future__ import annotations

import json
import time

import httpx
import pytest

from app.local.config import Config
from app.local.egress import gate
from app.local.tools import searxncrawl, web_search
from tests import test_client_turns
from tests.conftest import make_app
from tests.test_client_turns import said, say
from tests.testdb import TEST_DATABASE_URL

model = test_client_turns.model         # a fixture, shared
LOOK_UP = "search the web for standing desks"


@pytest.fixture
async def shut(throwaway_schema, model, monkeypatch):
    """An engine whose book takes no row, and what reached the search service all the same."""
    app = await make_app(throwaway_schema, settings=Config(database_url=TEST_DATABASE_URL, providers="fake", egress_log=True))
    reached: list[httpx.Request] = []
    monkeypatch.setattr(web_search, "TRANSPORT", httpx.MockTransport(lambda r: (reached.append(r) if "q=" in str(r.url) else None) or httpx.Response(200, json={"results": []})))
    monkeypatch.setattr(searxncrawl, "_seen", (False, float("inf")))           # only the one way, so that nothing hides behind the other

    async def no_row(*_a):
        raise ConnectionError("no row is taken")
    async with app.router.lifespan_context(app):
        monkeypatch.setattr(gate.book(), "_do", no_row)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
            yield http, reached
    gate.use(None)


async def typed(http, question: str, thread: str | None = None) -> dict:
    res = await http.post("/v1/ask", json={"question": question, **({"threadId": thread} if thread else {})})
    done = [e for line in res.text.splitlines() if line.startswith("data: ") and (e := json.loads(line[6:]))["type"] == "done"]
    assert done, res.text[-600:]
    return done[0]


async def test_by_voice(shut, model):
    http, reached = shut
    began = time.monotonic()
    first = await say(http, LOOK_UP)
    heard = said(first)
    if gate.LINE not in heard:              # it came as background work: the next question gets it
        heard = said(await say(http, "what did you find", first["sessionId"]))
    assert gate.LINE in heard and time.monotonic() - began < 5
    assert reached == []
    again = await say(http, "how are you?", first["sessionId"])
    assert said(again).endswith("I'm well.") and again["sessionId"] == first["sessionId"] and not again["endSession"]


async def test_in_the_chat(shut):
    http, reached = shut
    began = time.monotonic()
    done = await typed(http, "Search the web for standing desks")
    assert done["answer"] == gate.LINE and time.monotonic() - began < 5
    assert reached == [] and not [n for n in done["notices"] if n["code"] == gate.NOT_RECORDED]          # said once
    after = await typed(http, "What time is it?", done["threadId"])
    assert after["threadId"] == done["threadId"] and ":" in after["answer"]


async def test_a_second_way_out_is_not_waited_for(shut):
    _http, _reached = shut
    for _ in range(2):
        began = time.monotonic()
        with pytest.raises(gate.NotRecorded):
            async with gate.going_out(gate.PAGE, to="a.test", text=""):
                pytest.fail("it went out")
    assert time.monotonic() - began < 0.05
