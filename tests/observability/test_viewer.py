"""Records reach the viewer once each, whatever breaks (VOX-OBS-003), and leave it at an erase (VOX-OBS-008).
The viewer is a fake (fake_langfuse.py)."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest

from app.local.observability import sending, store
from app.local.voice import replying
from tests.observability.fake_langfuse import ACCOUNT, SECRET


async def waiting(pool) -> int:
    return (await store.counts(pool)).waiting


async def test_without_a_key_nothing_is_asked(app, pool, viewer, langfuse, tell):
    await tell(3)
    await viewer.look()
    assert langfuse.calls == [] and await waiting(pool) == 3
    assert await viewer.state() == "not_configured"


async def test_what_waited_is_sent_once_oldest_first(app, pool, viewer, langfuse, tell, key, monkeypatch):
    monkeypatch.setattr(sending, "BATCH", 2)
    for hours in (5, 1, 3):
        await tell(started_at=datetime.now(UTC) - timedelta(hours=hours), attributes={"step": hours})
    await viewer.look()
    await viewer.look()
    assert [langfuse.about(s)["langfuse.observation.metadata.step"] for s in langfuse.spans] == ["5", "3", "1"]
    assert await waiting(pool) == 0 and await viewer.state() == "running"


async def test_a_stopped_viewer_loses_nothing(app, pool, viewer, langfuse, tell, key):
    langfuse.up = False
    await tell(3)
    await viewer.look()
    assert (await viewer.state(), await waiting(pool)) == ("stopped", 3)
    langfuse.up = True
    await viewer.look()
    assert len(set(langfuse.ids())) == len(langfuse.ids()) == 3


@pytest.mark.parametrize("took", [True, False])
async def test_a_lost_answer_is_settled_by_asking(app, pool, viewer, langfuse, tell, key, took):
    await tell(3)
    langfuse.break_after_taking, langfuse.break_before_taking = took, not took
    await viewer.look()
    assert await waiting(pool) == 3                     # nobody knows
    langfuse.break_after_taking = langfuse.break_before_taking = False
    await tell(1)
    await viewer.look()
    assert len(set(langfuse.ids())) == len(langfuse.ids()) == 4 and await waiting(pool) == 0


async def test_an_engine_that_stopped_between_sending_and_noting_sends_nothing_twice(app, pool, viewer, langfuse, tell, key,
                                                                                     monkeypatch):
    await tell(3)
    real = store.sent

    async def dies(*_):
        raise RuntimeError("the engine is gone")

    monkeypatch.setattr(store, "sent", dies)
    await viewer.look()
    monkeypatch.setattr(store, "sent", real)
    again = sending.Sender(app)                         # the next start
    await again.look()
    assert len(langfuse.ids()) == 3 and await waiting(pool) == 0


async def test_a_viewer_that_just_came_up_is_given_time_before_it_is_asked(app, pool, viewer, langfuse, tell, key, monkeypatch):
    await tell(1)
    langfuse.break_after_taking = True
    await viewer.look()
    langfuse.break_after_taking = False
    langfuse.calls.clear()
    monkeypatch.setattr(sending, "SETTLE_S", 0.3)
    await asyncio.sleep(0.35)
    again = sending.Sender(app)
    await again.look()
    assert "GET /api/public/v2/observations" not in langfuse.calls and len(langfuse.ids()) == 1
    await asyncio.sleep(0.35)
    await again.look()
    assert len(langfuse.ids()) == 1 and await waiting(pool) == 0


@pytest.mark.parametrize("status", [400, 429])
async def test_a_batch_that_was_refused_waits_again(app, pool, viewer, langfuse, tell, key, status):
    await tell(2)
    langfuse.status = status
    await viewer.look()
    langfuse.status = None
    await viewer.look()
    assert len(langfuse.ids()) == 2 and await waiting(pool) == 0


async def test_a_wrong_key_is_said_and_a_new_one_is_used(app, pool, viewer, langfuse, tell, key):
    await key("sk-lf-wrong")
    await tell(1)
    await viewer.look()
    assert viewer.reason(None) == "credential_refused" and langfuse.spans == []
    await key()
    await viewer.look()
    assert viewer.reason(None) is None and len(langfuse.spans) == 1


async def test_a_lost_keychain_key_is_said(app, viewer, tell, key):
    app.state.secret_keys.key = None
    await tell(1)
    await viewer.look()
    assert viewer.reason(None) == "key_lost"


async def test_nothing_is_sent_while_a_reply_is_made(app, viewer, langfuse, tell, key):
    await tell(1)
    with replying.replying():
        look = asyncio.create_task(viewer.look())
        await asyncio.sleep(0.2)
        assert langfuse.spans == []
    await look
    assert len(langfuse.spans) == 1


async def test_what_the_viewer_is_given(app, viewer, langfuse, key, caplog):
    keeper = app.state.tracer
    turn, session = "0d0e0f10-1111-4222-8333-444455556666", "11111111-2222-4333-8444-555566667777"
    trace = turn.replace("-", "")
    keeper.emit(trace=trace, kind="model_call", duration_ms=120, attributes={
        "turn": turn, "session": session, "model": "llama3.2", "tokens_in": 900, "tokens_out": 12,
        "instructions_version": "natural-1a2b3c4d", "text": "zebra marker"})
    keeper.emit(trace=trace, kind="turn", root=True, status="complete", attributes={"turn": turn, "route": "llm"})
    await keeper.flush()
    with caplog.at_level(logging.DEBUG):
        await viewer.look()
    model, root = sorted(langfuse.spans, key=lambda s: "parentSpanId" not in s)
    assert model["traceId"] == root["traceId"] == trace and model["parentSpanId"] == root["spanId"] == trace[:16]
    assert int(model["endTimeUnixNano"]) - int(model["startTimeUnixNano"]) == 120_000_000
    about = langfuse.about(model)
    assert about["langfuse.observation.type"] == "generation" and about["langfuse.observation.model.name"] == "llama3.2"
    assert about["langfuse.observation.usage_details"] == '{"input": 900, "output": 12}'
    assert about["langfuse.session.id"] == session and about["langfuse.user.id"] == "shared"
    assert "zebra" not in str(langfuse.spans)
    assert SECRET not in caplog.text and ACCOUNT not in caplog.text


async def test_old_traces_are_removed_there_too(app, viewer, langfuse, tell, key):
    await tell(trace="a" * 32, started_at=datetime.now(UTC) - timedelta(days=31))
    await tell(trace="b" * 32)
    await viewer.look()
    await viewer.look()
    assert len(langfuse.ids()) == 2                     # once a day
    viewer._seen[None].aged = None
    await viewer.look()
    assert {t for t, _ in langfuse.ids()} == {"b" * 32}


async def test_a_long_list_is_read_to_its_end(app, viewer, langfuse, tell, key):
    langfuse.page = 2
    for n in range(5):
        await tell(trace=f"{n:032x}")
    await viewer.look()
    assert len(langfuse.ids()) == 5
    async with viewer.erasing(None):
        pass
    assert langfuse.ids() == []


# ── erase ────────────────────────────────────────────────────────────────────


@pytest.fixture
def http(app):
    import httpx

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def erase(http) -> str:
    res = await http.delete("/v1/data", headers={"X-Confirm": "delete-all"})
    assert res.status_code == 204
    return res.headers["X-Trace-Viewer"]


async def test_an_erase_reaches_the_viewer(app, pool, viewer, langfuse, tell, key, http, monkeypatch):
    assert await erase(http) == "none"                  # it never had anything
    await key()
    await tell(2)
    await viewer.look()
    app.state.tracer.emit(trace="c" * 32, kind="gate")  # still in the queue
    assert await erase(http) == "removed"
    await app.state.tracer.flush()
    assert langfuse.ids() == [] and (await store.counts(pool)).stored == 0


async def test_an_erase_with_the_viewer_stopped_is_owed_and_done_first(app, pool, viewer, langfuse, tell, key, http, tmp_path):
    await tell(2)
    await viewer.look()
    langfuse.up = False
    assert await erase(http) == "owed"
    assert (await http.get("/v1/traces/status")).json()["eraseOwed"] is True
    [mark] = (viewer._owed).iterdir()
    assert (mark.name, mark.read_bytes()) == ("shared", b"")
    langfuse.up = True
    await key()                                         # the key went with the data: it is entered again
    await tell(1, trace="d" * 32)
    langfuse.calls.clear()
    await viewer.look()
    assert {t for t, _ in langfuse.ids()} == {"d" * 32}
    assert langfuse.calls.index("DELETE /api/public/traces") < langfuse.calls.index("POST /api/public/otel/v1/traces")
    assert (await http.get("/v1/traces/status")).json()["eraseOwed"] is False


async def test_an_erase_right_after_sending_stays_owed(app, viewer, langfuse, tell, key, http, monkeypatch):
    await tell(1)
    await viewer.look()
    monkeypatch.setattr(sending, "SETTLE_S", 60.0)
    assert await erase(http) == "owed"


# ── what is shown ────────────────────────────────────────────────────────────


async def test_the_status_and_the_tools_section(app, viewer, langfuse, tell, key, http):
    async def tool():
        rows = {t["id"]: t for t in (await http.get("/v1/tools")).json()["tools"]}
        return rows["langfuse"]

    await tell(2)
    assert ((await tool())["state"], (await tool())["group"]) == ("ready", "developer")
    status = (await http.get("/v1/traces/status")).json()
    assert (status["viewer"], status["stored"], status["waiting"], status["reason"]) == ("running", 2, 2, None)
    langfuse.up = False
    assert ((await tool())["state"], (await tool())["reasonCode"]) == ("off", "not_running")
    await key("sk-lf-wrong")
    langfuse.up = True
    await viewer.look()
    assert ((await tool())["state"], (await tool())["reasonCode"]) == ("needs_setup", "credential_refused")
    assert SECRET not in (await http.get("/v1/connectors")).text
