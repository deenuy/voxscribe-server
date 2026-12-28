"""What a trace may hold, the queue, the writer, and the bounds of the store (VOX-OBS-002, 004, 010)."""
from __future__ import annotations

import asyncio
import statistics
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import psycopg
import pytest

from app.local import retention
from app.local.config import Config
from app.local.observability import spans, store
from app.local.observability.tracer import NoTracer, Tracer, tracer
from tests.conftest import make_app

MARKER = "zebra marker, call me at 555 0100"
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)


def test_nothing_gets_through_any_attribute_that_is_a_text():
    for value in (MARKER, "Zebra", "zebra-marker", "fake.person@example.test", "sk-lf-aaaa-bbbb", "", None, ["zebra"], {"a": 1}, 1.5):
        kept = spans.kept(dict.fromkeys(spans.ATTRIBUTES, value))
        assert set(kept) <= {"model"} and " " not in str([*kept.values()])  # a model's name is the engine's own setting
    assert spans.kept({"prompt": "x", "text": "x", "args": "x", "duration": 1}) == {}


def test_what_is_on_the_list_is_kept():
    turn = str(uuid.uuid4())
    given = {"turn": turn, "tool": "calc.evaluate", "agent": "researcher", "model": "gemma4:12b", "tokens_in": 12,
             "route": "control.slower", "early": True, "instructions_version": "natural-1a2b3c4d", "error_code": "timeout"}
    assert spans.kept(given) == given
    assert spans.kept({"error_code": "unknown_field:zebra"}) == {"error_code": "unknown_field"}


def test_a_name_and_a_status_are_codes_too():
    made = spans.make(trace="a" * 32, kind="gate", name=MARKER, status=MARKER, started_at=NOW, duration_ms=-5, tenant=None)
    assert (made.name, made.status, made.duration_ms) == ("gate", "unknown", 0)


def test_an_evaluation_with_a_persons_key_is_refused():
    with pytest.raises(ValueError):
        spans.make(trace="a" * 32, kind="evaluation", status="ok", started_at=NOW, duration_ms=0, tenant="t_1")
    with pytest.raises(ValueError):
        spans.make(trace="a" * 32, kind=MARKER, status="ok", started_at=NOW, duration_ms=0, tenant=None)


async def test_a_full_queue_drops_the_newest_and_counts(app, pool):
    small = Tracer(app, size=3)
    for n in range(5):
        small.emit(trace="a" * 32, kind="gate", attributes={"step": n})
    assert small.dropped == 2
    await small.flush()
    assert [s.attributes["step"] for s in await store.trace(pool, "a" * 32)] == [0, 1, 2]


async def test_handing_over_takes_no_time(app):
    keeper, took = app.state.tracer, []
    for _ in range(1500):
        started = time.perf_counter()
        keeper.emit(trace="a" * 32, kind="gate", attributes={"step": 1, "category": "ok", "chars": 40})
        took.append((time.perf_counter() - started) * 1000)
    assert statistics.quantiles(took, n=100)[94] < 1.0          # VOX-OBS-004 item 1


async def test_a_store_that_is_down_is_counted_and_said(app, tell):
    async def broken(*_a, **_k):
        raise psycopg.OperationalError("down")

    keeper, real = app.state.tracer, store.add
    store.add = broken
    try:
        await tell(3)
    finally:
        store.add = real
    assert (keeper.dropped, keeper.state) == (3, "degraded")
    await tell(1)
    assert keeper.state == "ok"


async def test_a_bad_span_never_reaches_its_caller(app):
    app.state.tracer.emit(trace="a" * 32, kind="nonsense")
    app.state.tracer.span("run", "run", run_id="not an id", duration_ms=1, status="ok", attributes={})
    assert app.state.tracer.dropped == 2


async def test_what_waits_is_written_at_shutdown(app, pool):
    keeper = app.state.tracer
    keeper.start()
    keeper.emit(trace="b" * 32, kind="gate")
    await keeper.stop()
    assert len(await store.trace(pool, "b" * 32)) == 1


async def test_shutdown_does_not_wait_for_a_store_that_hangs(app, monkeypatch):
    from app.local.observability import tracer as module

    monkeypatch.setattr(module, "STOP_S", 0.1)
    monkeypatch.setattr(store, "add", lambda *_: asyncio.sleep(30))
    app.state.tracer.emit(trace="b" * 32, kind="gate")
    started = time.monotonic()
    await app.state.tracer.stop()
    assert time.monotonic() - started < 2


@pytest.mark.parametrize("mode", ["senior_care", "classroom"])
async def test_restricted_products_keep_nothing(throwaway_schema, monkeypatch, mode):
    from tests.voice.unit.tool_fakes import load_profile

    monkeypatch.setattr("app.local.app.load_profile", lambda _path: load_profile(mode))
    app = await make_app(throwaway_schema)
    try:
        assert isinstance(tracer(app), NoTracer) and not hasattr(app.state, "trace_viewer")
    finally:
        await app.state.store.close()


def test_an_app_without_state_has_no_tracer():
    assert tracer(SimpleNamespace()).state == "off"


# ── the store's bounds ───────────────────────────────────────────────────────


async def test_a_record_is_never_changed(pool, tell):
    await tell()
    async with pool.connection() as conn:
        for change in ("status = 'failed'", "attributes = '{\"a\": 1}'", "duration_ms = 9"):
            with pytest.raises(psycopg.errors.RestrictViolation):
                await conn.execute(f"UPDATE trace_records SET {change}")
            await conn.rollback()
        await conn.execute("UPDATE trace_records SET exported_at = now(), claimed_at = now()")


async def test_the_oldest_go_first_and_what_the_viewer_never_had_is_counted(app, pool, tell):
    day = timedelta(days=1)
    for age in (40, 31, 29, 2, 1):
        await tell(started_at=datetime.now(UTC) - age * day, attributes={"step": age})
    [first, *_] = await store.claim(pool, 1)
    await store.sent(pool, [(first.trace_id, first.span_id)])           # the oldest had been sent
    await retention.run_sweep_once(pool, 0, 0, trace_days=30, trace_bytes=10**9)
    assert [s.attributes["step"] for s in await store.trace(pool, "a" * 32)] == [29, 2, 1]
    assert (await store.counts(pool)).removed_unsent == 1
    async with pool.connection() as conn:
        [(size,)] = await (await conn.execute(
            "SELECT sum(pg_column_size(t.*)) FROM trace_records t WHERE started_at > now() - interval '3 days'")).fetchall()
    await retention.run_sweep_once(pool, 0, 0, trace_days=30, trace_bytes=int(size))
    assert [s.attributes["step"] for s in await store.trace(pool, "a" * 32)] == [2, 1]
    assert (await store.counts(pool)).removed_unsent == 2


@pytest.mark.parametrize(("name", "value"), [
    ("VOXSCRIBE_TRACE_MAX_MB", "0"), ("VOXSCRIBE_TRACE_RETENTION_DAYS", "0"),
    ("VOXSCRIBE_TRACE_VIEWER_URL", "http://192.0.2.7:3000"), ("VOXSCRIBE_TRACE_VIEWER_URL", "https://cloud.langfuse.com"),
    ("VOXSCRIBE_TRACE_VIEWER_URL", "http://localhost.example.test:3000"),
])
def test_a_setting_that_unbinds_traces_or_sends_them_away_stops_the_start(monkeypatch, capsys, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit):
        Config.from_env(env_file="/nonexistent")
    assert name in capsys.readouterr().err


def test_the_defaults_and_a_loopback_viewer_are_accepted(monkeypatch):
    monkeypatch.setenv("VOXSCRIBE_TRACE_VIEWER_URL", "http://localhost:3100")
    made = Config.from_env(env_file="/nonexistent")
    assert (made.trace_retention_days, made.trace_max_mb, made.trace_viewer_url) == (30, 1024, "http://localhost:3100")
