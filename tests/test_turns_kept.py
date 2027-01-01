"""A spoken turn whose client lost its connection is run once and told once (app/local/turns/kept.py)."""
from __future__ import annotations

import asyncio
import uuid

from app.local.turns import kept
from tests.test_client_turns import STREAM, engine, frames, model, rows, running, said, say, served, until  # noqa: F401 - `model` and `running` are fixtures

TWO = "tell me two things"


def asks(text: str = TWO, **more) -> dict:
    return {"text": text, "turnId": str(uuid.uuid4()), "keep": True} | more


async def leave_after_the_first(http, body: dict) -> str:
    """Reads the first sentence and is gone. Returns the conversation."""
    async with http.stream("POST", "/v1/voice/turns", headers=STREAM, json=body) as r:
        assert await anext(frames(r)) == ("sentence", {"index": 0, "text": "The first.", "decision": "pass", "category": "ok", "progress": False})
        return r.headers["X-Voice-Session"]


async def test_the_engine_says_that_it_keeps_turns(running):  # noqa: F811
    assert (await running[1].get("/v1/wake/profile")).json()["keepsTurns"] is True


async def test_it_goes_on_without_its_client_and_is_read_along_from_the_start(running, model):  # noqa: F811
    app, _ = running
    model.reply, model.hold = ["The first.", "The second."], asyncio.Event()
    body = asks()
    async with served(app) as http:
        session = await leave_after_the_first(http, body)
        await asyncio.sleep(0.3)
        assert model.stopped == 0
        async with http.stream("POST", "/v1/voice/turns", headers=STREAM, json=body) as r:
            events = frames(r)
            assert (await anext(events))[1]["index"] == 0       # what it had is told again, with its number
            model.hold.set()
            rest = [e async for e in events]
        assert [d["text"] for k, d in rest if k == "sentence"] == ["The second."] and rest[-1][1]["sessionId"] == session
        after = (await http.post("/v1/voice/turns", json=asks("something else", sessionId=session))).json()
        assert after["sessionId"] == session                    # the conversation goes on
    assert len(model.asked) == 2


async def test_twice_at_once_is_one(running, model):  # noqa: F811
    app, _ = running
    body = asks("set a timer for ten minutes")
    async with served(app) as http:
        one, two = [r.json() for r in await asyncio.gather(*(http.post("/v1/voice/turns", json=body) for _ in range(2)))]
    assert one == two and await rows(app, "SELECT count(*) FROM reminders") == [(1,)]


async def test_who_speaks_over_the_reply_stops_it(running, model):  # noqa: F811
    app, _ = running
    model.reply, model.hold = ["The first.", "The second."], asyncio.Event()
    body = asks()
    async with served(app) as http:
        await leave_after_the_first(http, body)
        assert (await http.post(f"/v1/voice/turns/{body['turnId']}/stop")).json() == {"stopped": True}

        async def stopped():
            return model.stopped == 1
        await until(stopped)
        assert (await http.post(f"/v1/voice/turns/{body['turnId']}/stop")).json() == {"stopped": False}
        assert said((await http.post("/v1/voice/turns", json=body)).json()) == "The first."     # and sent again it is not begun anew
    assert len(model.asked) == 1


async def test_after_a_restart_it_is_told_from_what_was_kept_and_not_run_again(throwaway_schema, model):  # noqa: F811
    whole, half = asks("how are you"), asks("set a timer for ten minutes")
    async with engine(throwaway_schema) as (app, http):
        first = (await http.post("/v1/voice/turns", json=whole)).json()
        await http.post("/v1/voice/turns", json=half)
        async with app.state.store.pool.connection() as conn:       # as if the engine had stopped before its reply was over
            await conn.execute("DELETE FROM replies WHERE meeting_id = (SELECT meeting_id FROM turns WHERE id = %s)", (half["turnId"],))
            await conn.commit()
    async with engine(throwaway_schema) as (app, _):
        async with served(app) as http:
            async with http.stream("POST", "/v1/voice/turns", headers=STREAM, json=whole) as r:
                (kind, told), *_ = [e async for e in frames(r)]
            assert kind == "sentence" and told["index"] == kept.FIRST_INDEX and told["text"] == said(first)
            assert said((await http.post("/v1/voice/turns", json=half)).json()) == kept.CUT_OFF_LINE
        assert await rows(app, "SELECT count(*) FROM reminders") == [(1,)]
    assert len(model.asked) == 1
