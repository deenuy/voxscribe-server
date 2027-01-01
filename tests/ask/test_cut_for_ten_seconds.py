"""The network between the app and the engine is gone for ten seconds, in the middle of a chat. Counted here, at the engine: one run, one search, one action,
and the answer is there within fifteen seconds of the cut. Invented people and pages."""
from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest

from app.local.ask.live import Answers
from tests.ask.conftest import asked, fetch
from tests.ask.test_goals import Script, the_web  # noqa: F401 - `the_web` is a fixture
from tests.relay import Relay
from tests.test_client_turns import served, until

CUT_S, WITHIN_S = 10.0, 15.0


async def until_answered(url: str, body: dict, seen: list[dict]) -> dict:
    """As the app does it: the same message with the same id, each second, until its answer has come to an end."""
    while True:
        try:
            async with httpx.AsyncClient(base_url=url, timeout=httpx.Timeout(2.0)) as http, http.stream("POST", "/v1/ask", json=body) as r:
                assert r.status_code == 200
                async for line in r.aiter_lines():
                    if line.startswith("data: "):
                        seen.append(event := json.loads(line[6:]))
                        if event["type"] in ("done", "error"):
                            return event
        except httpx.HTTPError:
            await asyncio.sleep(1)


async def cut_while(app, body: dict, when: str, go: asyncio.Event) -> dict:
    loop, seen = asyncio.get_running_loop(), []
    async with served(app) as http, Relay(http.base_url.port) as relay:
        if when == "before it arrives":
            await relay.cut()
        answer = asyncio.create_task(until_answered(relay.url, body, seen))

        async def there():
            return [r for r in Answers.of(app)._runs.values() if r.id == body["messageId"]]

        async def in_the_middle():
            return any(e["type"] in ("doing", "step") for e in seen)
        if when == "before the first word":
            await until(there)
        elif when == "in the middle":
            await until(in_the_middle)
        began = loop.time()
        if when != "before it arrives":
            await relay.cut()
        await asyncio.sleep(CUT_S / 2)
        go.set()                            # the engine goes on meanwhile
        await asyncio.sleep(CUT_S / 2)
        await relay.back()
        end = await asyncio.wait_for(answer, 30)
        assert loop.time() - began < WITHIN_S
        return end


@pytest.mark.parametrize("when", ["before it arrives", "before the first word", "in the middle"])
async def test_a_question_for_the_web_is_one_run_and_one_search(running, the_web, monkeypatch, when):  # noqa: F811
    app, _ = running
    go = asyncio.Event()

    class Slow(Script):
        async def stream(self, purpose, task, **kw):
            if purpose == "web_write":
                await go.wait()
            async for word in super().stream(purpose, task, **kw):
                yield word
    monkeypatch.setattr("app.local.ask.graph.Models", lambda _app: Slow(writes=["Maison Verte looks for one [2]."] * 3))
    body = {"question": "Research who hires violin teachers in Lyon", "messageId": str(uuid.uuid4())}
    end = await cut_while(app, body, when, go)
    assert end["type"] == "done" and end["id"] == body["messageId"] and "Maison Verte" in end["answer"]
    assert await fetch(app, "SELECT count(*) FROM ask_runs") == [(1,)]
    assert len(the_web.sent) == 1


@pytest.mark.parametrize("when", ["before it arrives", "before the first word"])
async def test_a_yes_does_what_it_says_once(running, the_web, monkeypatch, when):  # noqa: F811
    app, http = running
    monkeypatch.setattr("app.local.ask.graph.Models", lambda _app: Script(writes=["- **Maison Verte** looks for a violin teacher [1]."] * 3))
    offer, _ = await asked(app, "Send me new violin posts in Lyon every morning", thread=None)
    option = offer["card"]["options"][0]
    body = {"question": option["text"], "threadId": offer["threadId"], "messageId": str(uuid.uuid4()), "picked": {"run": offer["id"], "key": option["key"]}}
    end = await cut_while(app, body, when, asyncio.Event())
    assert end["type"] == "done" and end["id"] == body["messageId"]
    assert len((await http.get("/v1/routines")).json()["items"]) == 1
    assert await fetch(app, "SELECT count(*) FROM ask_runs WHERE id = %s", body["messageId"]) == [(1,)]
