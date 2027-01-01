"""The traces in the person's own Langfuse: with words on this machine and without any elsewhere, never in the way, and gone when they are deleted here."""
from __future__ import annotations

import base64
import json
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

from app.local import forget_conversation, retention, tenancy
from app.local.config import Config
from app.local.egress import gate
from app.local.observability import langfuse, trace
from app.local.tools import builtin
from app.local.usage import meter
from tests.conftest import make_app
from tests.testdb import TEST_DATABASE_URL

WORD = "lanternwort"
KEYS = {"langfuse": True, "langfuse_public_key": "pk-made-up", "langfuse_secret_key": "the-made-up-secret"}


class Viewer:
    """Langfuse, as far as it is asked."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.away = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if self.away:
            raise httpx.ConnectError("nobody is there")
        return httpx.Response(200, json={})

    @property
    def spans(self) -> list[dict]:
        found = []
        for r in self.asked:
            if r.url.path.endswith("/otel/v1/traces"):
                for s in json.loads(r.content)["resourceSpans"][0]["scopeSpans"][0]["spans"]:
                    found.append(s | {"of": {a["key"]: next(iter(a["value"].values())) for a in s["attributes"]}})
        return found

    @property
    def deleted(self) -> set[str]:
        return {t for r in self.asked if r.method == "DELETE" for t in json.loads(r.content)["traceIds"]}


@pytest.fixture
def viewer(monkeypatch) -> Viewer:
    v = Viewer()
    monkeypatch.setattr(langfuse, "TRANSPORT", httpx.MockTransport(v))
    return v


@pytest.fixture
async def made(throwaway_schema, tmp_path, viewer):
    """made(url=...): the app with its exporter, and nothing running on its own."""
    apps = []

    async def app(**settings):
        found = await make_app(throwaway_schema, settings=Config(database_url=TEST_DATABASE_URL, data_dir=str(tmp_path), providers="fake", **{**KEYS, **settings}))
        apps.append(found)
        return found
    yield app
    gate.use(None)
    for found in apps:
        await found.state.store.close()


async def _do(app, sql: str, *params) -> list[tuple]:
    async with app.state.store.pool.connection() as conn:
        cur = await conn.execute(sql, params)
        rows = await cur.fetchall() if cur.description else []
        await conn.commit()
        return rows


async def _a_turn(app) -> tuple[str, str]:
    """A spoken turn with a model call and a tool, as the engine tells of it. (the conversation, the turn)"""
    meeting, turn = str(uuid.uuid4()), str(uuid.uuid4())
    await _do(app, "INSERT INTO meetings (id, title, status, origin) VALUES (%s, 'Conversation', 'done', 'wake')", meeting)
    await _do(app, "INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at) VALUES (%s, %s, 1, %s, '2026-05-01T10:00:00Z')", turn, meeting, f"where does {WORD} grow")
    await _do(app, "INSERT INTO replies (id, meeting_id, turn_n, text, created_at) VALUES (%s, %s, 1, %s, '2026-05-01T10:00:00Z')", str(uuid.uuid4()), meeting, f"{WORD} grows by the pond")
    trace.begin(app, turn_id=turn, session_id=meeting, text=f"where does {WORD} grow", policy=SimpleNamespace(), since_ms=0)
    with meter.Call(provider="ollama", model="small:3b", own_machine=True, chars_in=10, feature="reply") as call:
        call.asked([{"role": "system", "content": "You are Vox."}, {"role": "user", "content": f"where does {WORD} grow"}])
        call.wrote(f"{WORD} grows ")
        call.wrote("by the pond")
        call.counted(20, 6)
    trace.current().add("tool_call", tool=builtin.WEB_SEARCH, said=({"query": WORD, "api_key": "abcd1234"}, {"text": f"{WORD}: a plant"}))
    trace.current().close([], decision="pass", category="ok", ended="complete")
    return meeting, turn


# ── what it gets ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("address", ["http://127.0.0.1:3100", "http://localhost:3100/"])
async def test_on_this_machine_it_gets_the_words(made, viewer, address):
    app = await made(langfuse_url=address)
    meeting, turn = await _a_turn(app)
    await app.state.langfuse.flush()
    [request] = viewer.asked
    assert request.headers["authorization"] == "Basic " + base64.b64encode(b"pk-made-up:the-made-up-secret").decode() and request.headers["x-langfuse-ingestion-version"] == "4"
    spans = {s["of"]["langfuse.observation.metadata.kind"]: s for s in viewer.spans}
    assert {s["traceId"] for s in viewer.spans} == {turn.replace("-", "")} and {s["of"]["langfuse.session.id"] for s in viewer.spans} == {meeting}
    root, asked, tool = spans["turn"]["of"], spans["model_call"]["of"], spans["tool_call"]["of"]
    assert "parentSpanId" not in spans["turn"] and (root["langfuse.observation.input"], root["langfuse.observation.output"]) == (f"where does {WORD} grow", f"{WORD} grows by the pond")
    assert asked["langfuse.observation.type"] == "generation" and json.loads(asked["langfuse.observation.input"])[0]["content"] == "You are Vox."
    assert asked["langfuse.observation.output"] == f"{WORD} grows by the pond" and json.loads(asked["langfuse.observation.usage_details"]) == {"input": 20, "output": 6}
    assert json.loads(tool["langfuse.observation.input"]) == {"query": WORD, "api_key": "[key]"} and "a plant" in tool["langfuse.observation.output"]
    # and the engine's own record of the same trace holds none
    await app.state.tracer.flush()
    assert await _do(app, "SELECT count(*) > 3 FROM trace_records") == [(True,)] and WORD not in str(await _do(app, "SELECT t::text FROM trace_records t"))


@pytest.mark.parametrize("address", ["https://cloud.langfuse.com", "http://192.0.2.7:3100", "https://127.0.0.1.example.com", "https://localhost.example.com", "http://engine.local:3100"])
async def test_anywhere_else_it_gets_no_word(made, viewer, address):
    app = await made(langfuse_url=address)
    _meeting, turn = await _a_turn(app)
    await app.state.langfuse.flush()
    assert viewer.spans and {s["traceId"] for s in viewer.spans} == {turn.replace("-", "")}
    assert WORD not in viewer.asked[0].content.decode() and not any("input" in name or "output" in name for s in viewer.spans for name in s["of"] if name.startswith("langfuse.observation.") and "metadata" not in name)


async def test_what_goes_elsewhere_is_in_the_book_of_outside_calls(made, viewer):
    app = await made(langfuse_url="https://cloud.langfuse.com", egress_log=True)
    await _a_turn(app)
    await app.state.langfuse.flush()
    await gate.settle()
    [(kind, to, sent)] = await _do(app, "SELECT kind, destination, sent FROM egress_log")
    assert (kind, to) == ("traces", "cloud.langfuse.com") and WORD not in sent and "the-made-up-secret" not in sent


# ── never in the way ─────────────────────────────────────────────────────────


async def test_while_it_is_away_nothing_waits_and_nothing_breaks(made, viewer, caplog):
    app = await made()
    viewer.away = True
    began = time.perf_counter()
    await _a_turn(app)
    for _ in range(100):
        trace.current().add("tool_call", tool=builtin.WEB_SEARCH, said=("x" * 1000, "y"))
    assert time.perf_counter() - began < 1.0 and viewer.asked == []           # nobody has sent anything yet: it is on the queue
    await app.state.langfuse.flush()
    assert app.state.langfuse.dropped > 100 and len(viewer.asked) == 1          # tried once, and not again for a minute
    assert WORD not in caplog.text and "the-made-up-secret" not in caplog.text
    await app.state.tracer.flush()
    assert await _do(app, "SELECT count(*) > 100 FROM trace_records") == [(True,)]


async def test_it_is_off_without_the_switch_or_a_key_and_says_none(made, viewer):
    for settings in ({"langfuse": False}, {"langfuse_secret_key": ""}, {"langfuse_public_key": ""}, {"voice_mode": "seniorcare"}):
        app = await made(**settings)
        app.state.tracer.emit(trace="a" * 32, kind="turn", said=(WORD, WORD)) if hasattr(app.state, "tracer") else None
        assert getattr(app.state, "langfuse", None) is None or not hasattr(app.state, "tracer")
    assert viewer.asked == [] and "the-made-up-secret" not in repr(Config(providers="fake", **KEYS)) and "pk-made-up" not in repr(Config(providers="fake", **KEYS))


# ── what is deleted here is deleted there ────────────────────────────────────


async def test_a_deleted_conversation_goes_there_too_also_when_it_was_away(made, viewer):
    app = await made()
    meeting, turn = await _a_turn(app)
    viewer.away = True
    assert await forget_conversation.delete(app, meeting=meeting)
    await app.state.langfuse._deleting
    assert await _do(app, "SELECT trace_id FROM langfuse_deletions") == [(turn.replace("-", ""),)]       # it waits
    viewer.away, app.state.langfuse._away_until = False, 0.0
    viewer.asked.clear()
    await app.state.langfuse.round()
    assert viewer.deleted == {turn.replace("-", "")}
    await _do(app, "UPDATE langfuse_deletions SET at = now() - interval '20 minutes'")          # a step that came late is gone by then as well
    await app.state.langfuse.round()
    assert await _do(app, "SELECT 1 FROM langfuse_deletions") == []


async def test_what_is_named_twice_is_noted_once(made, viewer):
    app = await made()
    one = str(uuid.uuid4())
    for _ in range(2):
        async with app.state.store.pool.connection() as conn:
            await langfuse.let_go(conn, [one, one, one.replace("-", ""), "no identifier", None])
            await conn.commit()
    assert await _do(app, "SELECT trace_id FROM langfuse_deletions") == [(one.replace("-", ""),)]


async def test_an_erase_and_old_age_reach_it(made, viewer):
    app = await made()
    _meeting, turn = await _a_turn(app)
    await app.state.tracer.flush()
    await _do(app, "UPDATE trace_records SET started_at = now() - interval '40 days'")
    await retention.run_sweep_once(app.state.store.pool, 0, 0, 30, 10**9, langfuse_too=True)
    assert await _do(app, "SELECT trace_id FROM langfuse_deletions") == [(turn.replace("-", ""),)]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        assert (await http.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    await app.state.langfuse._deleting
    assert viewer.deleted == {turn.replace("-", "")}


async def test_the_trial_is_told_apart(made, viewer):
    app = await made()
    app.state.store.pool.trial_open = True
    try:
        with tenancy.tenant_scope(tenancy.TRIAL):
            await _a_turn(app)
        await app.state.langfuse.flush()
        assert {s["of"]["langfuse.environment"] for s in viewer.spans} == {"trial"}
    finally:
        app.state.store.pool.trial_open = False
        await app.state.store.pool.provisioner.drop(tenancy.TRIAL)


def test_a_row_waits_long_enough_for_a_late_step():
    assert langfuse.AGAIN >= timedelta(seconds=10 * langfuse.Exporter.gather_s)
