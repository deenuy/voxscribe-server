"""The short test of the reply model: bounded, one at a time, counted as itself, and it gives way to a person."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.local import llm_adapter, machine, speed_test, tenancy
from app.local.errors import EngineError
from app.local.voice import replying
from tests.usage.test_answers import ACTIVITY, LAST, WORDS

TEST = "/v1/runtime/test"


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(replying, "_NOTICE_S", 0.01)
    monkeypatch.setattr(replying, "_heard_at", None)


@pytest.fixture
def slow(monkeypatch):
    """A model server that answers its first word and then waits: `asked` are the requests, `go` lets it end."""
    class Slow:
        asked: list[dict] = []
        go = asyncio.Event()

        async def lines(self):
            yield json.dumps(WORDS[0]).encode() + b"\n"
            await self.go.wait()
            for line in (*WORDS[1:], LAST):
                yield json.dumps(line).encode() + b"\n"

        async def answer(self, request):
            self.asked.append(json.loads(request.content))
            return httpx.Response(200, content=self.lines())

    made, real = Slow(), httpx.AsyncClient
    made.asked, made.go = [], asyncio.Event()
    monkeypatch.setattr(llm_adapter.httpx, "AsyncClient",
                        lambda **o: real(**{**o, "transport": httpx.MockTransport(made.answer)}))
    return made


async def until(http, *states: str) -> dict:
    for _ in range(300):
        test = (await http.get(ACTIVITY)).json()["test"]
        if test and test["state"] in states:
            return test
        await asyncio.sleep(0.01)
    raise AssertionError(f"never {states}: {test}")


async def test_it_measures_through_the_reply_path_and_counts_as_itself(running, server, written):
    app, http = running
    server.lines = [*WORDS, LAST]
    began = await http.post(TEST)
    assert began.status_code == 202 and began.json()["state"] in ("waiting", "running")
    test = await until(http, "done")
    assert (test["measured"]["tokensPerSecond"], test["measured"]["state"], test["id"]) == (42.0, "done", began.json()["id"])
    assert test["measured"]["firstTokenMs"] is not None and test["measured"]["samples"]
    assert (await http.get(ACTIVITY)).json()["reply"] is None                   # a test is nobody's reply
    [found] = [r for r in await written(app) if r.kind == "chat"]
    assert (found.feature, found.tokens_out, found.status) == ("speed_test", 84, "ok")
    assert (await http.get("/v1/meetings")).json()["items"] == []               # and no conversation


async def test_it_asks_the_same_short_question_every_time(running, slow):
    _app, http = running
    slow.go.set()
    for _ in range(2):
        await http.post(TEST)
        await until(http, "done")
    first, second = slow.asked
    assert first == second and first["options"] == {"temperature": 0, "seed": 1, "num_predict": 96}
    assert first["messages"][-1] == {"role": "user", "content": speed_test.QUESTION} and first["model"] == "llama3.2"


async def test_a_second_request_gets_the_one_under_way(running, slow):
    _app, http = running
    one, two = (await http.post(TEST)).json(), (await http.post(TEST)).json()
    assert one["id"] == two["id"]
    await until(http, "running")
    assert (await http.post(TEST)).json()["id"] == one["id"] and len(slow.asked) == 1
    slow.go.set()
    await until(http, "done")


async def test_it_can_be_cancelled_at_any_moment_and_run_again(running, slow, written):
    app, http = running
    assert (await http.delete(TEST)).json()["test"] is None                     # nothing to stop
    test = speed_test.start(app)
    await speed_test.cancel(app)                                                # before its first step
    assert test.state == "cancelled" and slow.asked == []
    await http.post(TEST)
    while (await until(http, "running"))["measured"]["state"] != "writing":
        await asyncio.sleep(0.01)
    test = (await http.delete(TEST)).json()["test"]
    assert (test["state"], test["measured"]["state"], test["measured"]["tokensPerSecond"]) == ("cancelled", "stopped", None)
    assert [r.status for r in await written(app) if r.kind == "chat"] == ["stopped"]
    slow.go.set()
    await http.post(TEST)
    await until(http, "done")
    assert (await http.delete(TEST)).json()["test"]["state"] == "done"          # what is over stays as it was


async def test_it_stops_when_somebody_begins_to_talk(running, slow):
    _app, http = running
    await http.post(TEST)
    await until(http, "running")
    replying.heard()
    assert (await until(http, "gave_way"))["measured"]["tokensPerSecond"] is None


async def test_it_does_not_begin_while_somebody_talks(running, slow, monkeypatch):
    app, http = running
    monkeypatch.setattr(speed_test, "WAIT_S", 0.05)
    monkeypatch.setattr(replying, "_POLL_S", 0.01)

    async def quiet(_app, *, for_s, at_most_s):
        return await real(None, for_s=for_s, at_most_s=at_most_s)

    class NotPretend:
        state = None

    real = replying.quiet
    monkeypatch.setattr(speed_test.replying, "quiet", lambda _app, **o: real(NotPretend, **o))
    replying.heard()
    await http.post(TEST)
    await until(http, "gave_way")
    assert slow.asked == []


async def test_it_ends_in_time_and_says_so(running, slow, monkeypatch):
    _app, http = running
    monkeypatch.setattr(speed_test, "AT_MOST_S", 0.05)
    await http.post(TEST)
    await until(http, "timed_out")


@pytest.mark.parametrize("wrong, code", [({"error": httpx.ConnectError("no")}, "unreachable"), ({"status": 404}, "status_404")])
async def test_a_failure_is_a_state_with_a_code(running, server, wrong, code):
    _app, http = running
    for name, value in wrong.items():
        setattr(server, name, value)
    await http.post(TEST)
    test = await until(http, "failed")
    assert (test["measured"]["errorCode"], test["measured"]["firstTokenMs"]) == (code, None)


async def test_only_one_runs_whoever_asks_and_nobody_sees_the_other(tenant_engine, slow, monkeypatch):
    http, app, as_user = tenant_engine
    ann, bob = as_user("speed-ann"), as_user("speed-bob")
    assert (await http.post(TEST, headers=ann)).status_code == 202
    refused = await http.post(TEST, headers=bob)
    assert (refused.status_code, refused.json()["error"]) == (409, "test_in_progress")
    assert (await http.get(ACTIVITY, headers=bob)).json()["test"] is None
    assert (await http.delete(TEST, headers=bob)).json()["test"] is None
    assert app.state.speed_test.under_way
    assert (await http.delete(TEST, headers=ann)).json()["test"]["state"] == "cancelled"


async def test_the_engine_goes_down_without_waiting_for_it(app, slow):
    test = speed_test.start(app)
    await asyncio.sleep(0.05)
    await asyncio.wait_for(speed_test.stop(app), 1)
    assert test.state == "cancelled" and tenancy.current_tenant() is None
    speed_test.start(app)
    with tenancy.tenant_scope("somebody"), pytest.raises(EngineError):
        speed_test.start(app)
    await speed_test.stop(app)


async def test_the_page_names_the_machine_and_each_model_once(running, monkeypatch):
    app, http = running
    monkeypatch.setattr(machine, "_name", "Mac mini")
    body = (await http.get("/v1/runtime")).json()
    assert body["device"] == {"name": "Mac mini", "kind": "mac-mini"} and body["runtime"]["reachable"] is True
    assert len(body["models"]) == 1 and body["loaded"] == 1
