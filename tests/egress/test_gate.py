"""What leaves this machine is written down before it goes, with its exact words and its cause, and without a key (app/local/egress/)."""
from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace

import httpx
import psycopg
import pytest

from app.local import cause, forget_conversation, tenancy
from app.local.ask import web
from app.local.ask.routines import boards
from app.local.ask.store import AskStore
from app.local.config import Config
from app.local.egress import gate, rules, words
from app.local.feeds import tmdb
from app.local.memory_store import forgetting
from app.local.observability import trace
from app.local.phone import ntfy
from app.local.places import osm
from app.local.tools import searxncrawl, web_search
from tests.conftest import make_app
from tests.testdb import TEST_DATABASE_URL

pytestmark = pytest.mark.asyncio

MADE_UP = "-".join(("sk", "abcdefghij" * 2))         # the shape of a key, and none


async def _ask(url: str = "https://tides.test/today?place=Port+Ellen&api_key=k-9f8e7d6c5b", answer=None, **more) -> httpx.Response:
    async with gate.client(gate.PAGE, transport=httpx.MockTransport(answer or (lambda r: httpx.Response(200, text="high at noon"))), **more) as client:
        return await client.get(url, headers={"Authorization": "Bearer very-secret-thing"})


# ── the order of things ──────────────────────────────────────────────────────


async def test_the_row_stands_before_the_call_is_made(app, rows, throwaway_schema):
    found = []

    def answer(_request):
        with psycopg.connect(TEST_DATABASE_URL, options=f"-c search_path={throwaway_schema},public") as conn:       # another connection: it is committed
            found.append(conn.execute("SELECT destination, address, sent, outcome FROM egress_log").fetchall())
        return httpx.Response(200)
    await _ask(answer=answer)
    assert found == [[("tides.test", "https://tides.test/today", "place=Port Ellen\napi_key=[key]", None)]]
    (row,) = await rows()
    assert (row["outcome"], row["status_code"], row["method"], row["chars"]) == ("answered", 200, "GET", len(row["sent"])) and row["ended_at"] >= row["at"]


async def test_without_a_row_nothing_goes(app, rows, answers, monkeypatch, caplog):
    searched, opened = answers(web_search), answers(web)
    monkeypatch.setattr(web.SSRFGuard, "is_blocked", staticmethod(lambda _host: False))

    async def down(*_a):
        raise psycopg.OperationalError("lantern")
    monkeypatch.setattr(gate.book(), "_do", down)
    with caplog.at_level(logging.INFO):
        with pytest.raises(gate.NotRecorded):
            await _ask(answer=lambda _r: pytest.fail("it was sent"))
        assert await web_search.search("when does the lantern market open") == "[web_search: unavailable: NotRecorded]"
        assert await web.read("https://lantern.test/hours") == ""
    assert searched == [] and opened == []
    assert "lantern" not in caplog.text and "not written down, so not sent" in caplog.text


async def test_how_a_call_ended(app, rows):
    def gone(_request):
        raise httpx.ConnectTimeout("no word of it")
    with pytest.raises(httpx.ConnectTimeout):
        await _ask(answer=gone)
    await _ask(answer=lambda _r: httpx.Response(503))
    failed, refused = await rows()
    assert (failed["outcome"], failed["error_code"], failed["status_code"]) == ("failed", "ConnectTimeout", None)
    assert (refused["outcome"], refused["status_code"]) == ("answered", 503)


async def test_each_step_of_a_redirect_has_its_row(app, rows):
    def answer(request):
        return httpx.Response(302, headers={"location": "https://other.test/there"}) if request.url.host == "tides.test" else httpx.Response(200)
    await _ask(answer=answer, follow_redirects=True)
    assert [r["destination"] for r in await rows()] == ["tides.test", "other.test"]


async def test_what_stays_on_this_machine_is_not_in_it(app, rows):
    for host in ("127.0.0.1:11434", "localhost", "[::1]:9555"):
        await _ask(f"http://{host}/api/chat")
    assert await rows() == []


# ── every way out, with its own words ────────────────────────────────────────


async def test_a_web_search(app, rows, answers):
    seen = answers(web_search, {"results": [{"title": "Market", "url": "https://market.test", "content": "opens at nine"}]})
    assert "opens at nine" in await web_search.search("when does the lantern market open")
    (row,) = await rows()
    assert row["kind"] == "web_search" and row["destination"] == "public search engines" and "q=when does the lantern market open" in row["sent"] and len(seen) == 1


async def test_a_search_and_pages_through_the_reader_beside_the_engine(app, rows, monkeypatch):
    class Session:
        async def call(self, tool, arguments):
            return False, None, '{"results": []}'

    class Service:
        async def __aenter__(self):
            return Session()

        async def __aexit__(self, *_exc):
            return None
    monkeypatch.setattr(searxncrawl, "_seen", (True, float("inf")))
    monkeypatch.setattr("app.local.connectors.client.open_service", lambda *_a, **_k: Service())
    await searxncrawl.search("tallest lighthouse", 5)
    await searxncrawl.read(["https://light.test/a?token=abcdefgh", "https://tower.test/b"])
    assert [(r["kind"], r["destination"], r["sent"], r["address"]) for r in await rows()] == [
        ("web_search", "public search engines", "tallest lighthouse", None), ("page", "light.test", "token=[key]", "https://light.test/a"), ("page", "tower.test", "", "https://tower.test/b")]


async def test_a_page_a_board_and_the_map(app, rows, answers, monkeypatch):
    monkeypatch.setattr(web.SSRFGuard, "is_blocked", staticmethod(lambda _host: False))
    answers(web, lambda _r: httpx.Response(200, html="<p>Open from nine.</p>"))
    answers(boards, {"jobs": []})
    answers(osm, [{"lat": "55.6", "lon": "-6.2"}])
    await web.read("https://market.test/hours?day=friday")
    await boards.Reader(3).titles(boards.Ref(boards.GREENHOUSE, "lanternworks", ""))
    await osm.Osm(app.state.store.pool).town("Port Ellen")
    page, board, town = await rows()
    assert (page["kind"], page["address"], page["sent"]) == ("page", "https://market.test/hours", "day=friday")
    assert board["kind"] == "job_board" and "lanternworks" in board["address"]
    assert town["kind"] == "openstreetmap" and "q=Port Ellen" in town["sent"]


async def test_a_word_to_the_phone_without_what_opens_its_topic(app, rows, answers):
    answers(ntfy)
    settings = SimpleNamespace(ntfy_url="http://127.0.0.1:8090", ntfy_topic="quiet-harbour-77", ntfy_token="tk_abcdefgh")
    assert await ntfy.send(settings, "Reminder", "Water the ferns") is None
    (row,) = await rows()                       # also through a server beside the engine: it goes on to the phone
    assert row["kind"] == "phone" and "Water the ferns" in row["sent"]
    assert not any(secret in str(row) for secret in ("quiet-harbour-77", "tk_abcdefgh"))


async def test_the_list_of_films_without_its_key(app, rows, answers):
    from datetime import date

    from app.local.feeds.items import Prefs
    answers(tmdb, {"results": []})
    await tmdb.fetch("0123456789abcdef", Prefs(regions=("CA",)), date(2026, 5, 1), date(2026, 5, 8))
    found = await rows()
    assert found and all(r["kind"] == "films" and "region=CA" in r["sent"] and "0123456789abcdef" not in str(r) for r in found)


async def test_a_server_on_the_internet_is_told_without_its_credential(app, rows):
    httpx2 = pytest.importorskip("httpx2")
    from app.local.connectors.client import ServiceLink

    class Inner(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx2.Response(200, json={}, request=request)
    link = ServiceLink("key-1234567890", "maps.test", 10_000, "x-goog-api-key", gate.MAPS)
    link._inner = Inner()
    async with httpx2.AsyncClient(transport=link) as http:
        for method, params in (("initialize", {}), ("notifications/initialized", {}), ("tools/list", {}), ("tools/call", {"name": "search_places", "arguments": {"text_query": "bakery in Port Ellen"}})):
            await http.post("https://maps.test/mcp", json={"jsonrpc": "2.0", "method": method, "params": params})
    opened, asked = await rows()
    assert '"initialize"' in opened["sent"] and "bakery in Port Ellen" in asked["sent"] and asked["kind"] == "google_maps"
    assert "key-1234567890" not in str((opened, asked))


@pytest.mark.parametrize("text, left", [
    ("token=abc", "token=[key]"), ('{"api_key": "abc", "q": "ferns"}', '{"api_key": "[key]", "q": "ferns"}'), (f"use {MADE_UP} now", "use [key] now"),
    ("the key of the piece is C", "the key of the piece is C")])
async def test_a_key_is_taken_out(text, left):
    said = words.sent(f"https://a.test/?{text}", b"", "") if text.startswith("token") else words.sent("https://a.test/", text.encode(), "application/json")
    assert said == left


# ── its cause ────────────────────────────────────────────────────────────────


async def test_the_cause_is_on_the_row(app, rows):
    turn, session, run = (str(uuid.uuid4()) for _ in range(3))

    async def spoken():
        trace.begin(app, turn_id=turn, session_id=session, text="When does the market open?", policy=SimpleNamespace(), since_ms=0)
        await _ask()
        async with trace.job(app, "ask", of=run):           # a spoken turn that asks the answer graph
            await _ask()
    import asyncio
    await asyncio.create_task(spoken())
    with cause.because(cause.ROUTINE, "r-1"):
        await _ask()
    await _ask()
    assert [(r["cause"], r["cause_ref"], r["session_id"], r["turn_id"]) for r in await rows()] == [
        ("turn", turn, session, turn), ("ask", run, session, turn), ("routine", "r-1", None, None), (None, None, None, None)]


# ── whose it is, and when it goes ────────────────────────────────────────────


async def _sent_by(known: dict) -> None:
    with cause.because(cause.TURN, known["turn"], session=known["meeting"], turn=known["turn"]):
        await _ask("https://tides.test/?q=spoken")
    with cause.because(cause.ASK, known["ask"]):
        await _ask("https://tides.test/?q=typed")


async def test_the_rule_that_let_it_go_is_on_the_row(app, rows):
    with cause.because(cause.ASK, "q"):
        rules.note(rules.ASKED)
        async with gate.going_out(gate.WEB_SEARCH, to="search", text="lantern market"):
            pass
    async with gate.going_out(gate.PHONE, to="phone", text="ring"):
        pass
    assert [r["allowed_by_rule"] for r in await rows()] == ["asked_for_a_search", "notices_to_the_phone_on"]


async def test_a_conversation_takes_along_what_it_sent(app, rows, conversation):
    mine, other = await conversation(), await conversation()
    await _sent_by(mine)
    await _sent_by(other)
    await rows()
    await forget_conversation.delete(app, meeting=mine["meeting"])
    assert [r["sent"] for r in await rows()] == ["q=typed", "q=spoken", "q=typed"]
    await forget_conversation.delete(app, thread=mine["ask"])
    assert {r["cause_ref"] for r in await rows()} == {other["turn"], other["ask"]}


async def test_words_that_are_taken_out_of_the_history_are_out_of_the_book(app, rows, conversation):
    known = await conversation()
    await _sent_by(known)
    await rows()
    async with app.state.store.pool.connection() as conn:
        await forgetting.redact(conn, [known["turn"], known["ask"]])
        await conn.commit()
    assert [(r["sent"], r["address"], r["digest"], r["destination"]) for r in await rows()] == [("[removed]", "[removed]", "", "tides.test")] * 2


async def test_an_answer_of_a_routine_that_is_not_kept_leaves_its_search_on_record(app, rows, conversation):
    known = await conversation()
    with cause.because(cause.ASK, known["ask"]):
        await _ask()
    await rows()
    await AskStore(app.state.store.pool).drop(known["ask"])
    assert [r["cause_ref"] for r in await rows()] == [known["ask"]]


async def test_nobody_changes_what_was_sent(app, rows, do):
    await _ask()
    await rows()
    for change in ("sent = 'nothing'", "destination = 'nobody'", "outcome = 'stopped'"):
        with pytest.raises(psycopg.errors.RestrictViolation):
            await do(f"UPDATE egress_log SET {change}")


async def test_the_trial_has_its_own_and_says_so(app, rows):
    app.state.store.pool.trial_open = True
    try:
        with tenancy.tenant_scope(tenancy.TRIAL):
            await _ask()
            (row,) = await rows()
            assert row["test"] is True
        assert await rows() == []
    finally:
        app.state.store.pool.trial_open = False
        await app.state.store.pool.provisioner.drop(tenancy.TRIAL)


async def test_it_is_exported_and_erased_with_everything_else(app, rows):
    await _ask()
    await rows()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        archive = await client.get("/v1/data/export", headers={"X-Confirm": "export"})
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(archive.content)) as tar:
            assert b"Port Ellen" in tar.extractfile("tables/egress_log.jsonl").read()
        assert (await client.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    assert await rows() == []


async def test_what_is_older_than_a_year_goes(app, rows, do):
    from app.local.retention import run_sweep_once
    await _ask("https://old.test/")
    await rows()
    await do("ALTER TABLE egress_log DISABLE TRIGGER egress_log_no_change")
    await do("UPDATE egress_log SET at = now() - interval '366 days'")
    await _ask("https://new.test/")
    await rows()
    await run_sweep_once(app.state.store.pool, 0, 0, egress_days=365)
    assert [r["destination"] for r in await rows()] == ["new.test"]


# ── the switch ───────────────────────────────────────────────────────────────


async def test_switched_off_everything_goes_as_before(app, rows):
    gate.use(None)
    assert (await _ask()).text == "high at noon" and await rows() == []
    plain = gate.client(gate.PAGE)
    assert isinstance(plain._transport, httpx.AsyncHTTPTransport)
    await plain.aclose()


@pytest.mark.parametrize("mode, kept", [("default", True), ("seniorcare", False), ("classroom", False)])
async def test_senior_care_and_classroom_keep_no_book(throwaway_schema, tmp_path, mode, kept):
    made = await make_app(throwaway_schema, settings=Config(database_url=TEST_DATABASE_URL, data_dir=str(tmp_path), providers="fake", egress_log=True, voice_mode=mode))
    try:
        assert (gate.book() is not None) is kept
    finally:
        gate.use(None)
        await made.state.store.close()
