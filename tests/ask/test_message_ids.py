"""A message that has an id of its own is answered once, however often it is sent (docs/ask.md). The connection of the app is cut in each place where it can be."""
from __future__ import annotations

import asyncio
import uuid

from app.local.ask import graph, yes
from app.local.ask.live import Answers
from app.local.ask.store import AskStore
from tests.ask.conftest import asked, document, fetch, frames
from tests.ask.test_routes import TEXT, Q, held, started  # noqa: F401 - `held` is a fixture
from tests.test_client_turns import engine


def message(**more) -> dict:
    return {"question": Q, "messageId": str(uuid.uuid4())} | more


async def send(http, body, headers=None) -> list[dict]:
    got = await http.post("/v1/ask", json=body, headers=headers or {})
    assert got.status_code == 200, got.text
    return frames(got.text)


async def begun(app) -> None:
    for _ in range(1500):
        if any(r.events for r in Answers.of(app)._runs.values()):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it did not begin")


async def test_the_engine_says_that_it_knows_them(running):
    _, http = running
    assert (await http.get("/v1/ask")).json()["messageIds"] is True


async def test_sent_again_it_gives_the_answer_that_there_is(running, monkeypatch):
    app, http = running
    await document(app, "Harbour rules", TEXT)
    times, real = [], graph.ask

    async def counted(*a, **k):
        times.append(1)
        return await real(*a, **k)
    monkeypatch.setattr(graph, "ask", counted)
    body = message()
    first = await send(http, body)
    assert first[0]["id"] == first[-1]["id"] == body["messageId"] and first[-1]["type"] == "done"
    assert (await send(http, body))[-1] == first[-1]                # the engine still has its events
    Answers.of(app)._runs.clear()                                   # later: only the row
    later = await send(http, body)
    assert [e["type"] for e in later] == ["started", "done"] and later[0]["threadId"] == first[0]["threadId"]
    assert (later[-1]["id"], later[-1]["answer"], later[-1]["question"]) == (body["messageId"], first[-1]["answer"], Q)
    assert len(times) == 1 and await fetch(app, "SELECT count(*) FROM ask_runs") == [(1,)]


async def test_cut_after_it_arrived_and_sent_again_while_it_is_made(running, held):  # noqa: F811
    app, http = running
    await document(app, "Harbour rules", TEXT)
    body = message()
    first = asyncio.create_task(http.post("/v1/ask", json=body))
    await begun(app)
    first.cancel()                      # the connection goes, and the app never heard its first word
    again = asyncio.create_task(send(http, body))
    await asyncio.sleep(0.05)
    held.set()
    events = await again
    assert events[0]["type"] == "started" and events[-1]["type"] == "done" and events[-1]["id"] == body["messageId"]
    assert await fetch(app, "SELECT count(*) FROM ask_runs") == [(1,)]


async def test_twice_at_once_is_one_run(running, held):  # noqa: F811
    app, http = running
    await document(app, "Harbour rules", TEXT)
    body = message()
    both = [asyncio.create_task(send(http, body)) for _ in range(2)]
    await begun(app)
    held.set()
    one, two = await asyncio.gather(*both)
    assert one[-1]["type"] == "done" and one[-1] == two[-1]
    assert await fetch(app, "SELECT count(*) FROM ask_runs") == [(1,)]


async def test_cut_off_by_a_restart_it_is_not_begun_again(throwaway_schema, held):  # noqa: F811
    body = message()
    async with engine(throwaway_schema) as (app, http):
        await document(app, "Harbour rules", TEXT)
        request = asyncio.create_task(http.post("/v1/ask", json=body))
        await begun(app)
        for _ in range(500):
            if await fetch(app, "SELECT 1 FROM ask_runs"):
                break
            await asyncio.sleep(0.02)
        request.cancel()
    async with engine(throwaway_schema) as (app, http):
        held.set()
        events = await send(http, body)
        assert [e["type"] for e in events] == ["started", "error"] and events[-1]["code"] == "cut_off"
        assert await fetch(app, "SELECT count(*), count(answer) FROM ask_runs") == [(1, 0)]


async def test_an_option_that_was_pressed_is_done_once(running):
    app, http = running
    offer, _ = await asked(app, Q)
    await AskStore(app.state.store.pool).put_card(offer["id"], {"question": "Shall I?", "detail": "", "chosen": None, "dismissed": False,
                                                                "options": [{"key": "A", "text": "Yes, do that", "act": {"kind": yes.SAY, "line": "It is done."}}]})
    body = message(question="Yes, do that", threadId=offer["id"], picked={"run": offer["id"], "key": "A"})
    first = await send(http, body)
    assert first[-1]["answer"] == "It is done."
    Answers.of(app)._runs.clear()
    assert (await send(http, body))[-1]["answer"] == "It is done."
    assert (await http.post("/v1/ask", json=body | {"messageId": str(uuid.uuid4())})).status_code == 409        # another message: it was answered already
    assert await fetch(app, "SELECT count(*) FROM ask_runs WHERE question = 'Yes, do that'") == [(1,)]


async def test_without_an_id_each_is_a_question_of_its_own(running):
    app, http = running
    await document(app, "Harbour rules", TEXT)
    one, two = [await send(http, {"question": Q}) for _ in range(2)]
    assert one[-1]["id"] != two[-1]["id"] and await fetch(app, "SELECT count(*) FROM ask_runs") == [(2,)]


async def test_the_id_of_somebody_elses_message_gives_nothing_of_it(tenant_engine, held):  # noqa: F811
    http, app, as_user = tenant_engine
    run, request = await started(app, http, headers=as_user("ann"))
    got = await asyncio.wait_for(http.post("/v1/ask", json={"question": Q, "messageId": run}, headers=as_user("bob")), 30)        # were it begun, it would wait for `held`
    assert got.status_code == 409 and run not in got.text
    held.set()
    assert frames((await request).text)[-1]["type"] == "done"
