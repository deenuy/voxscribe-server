"""The books tools through Bookhound's connector, a service on this machine that the engine only visits
(VOX-TLS-016, VOX-TLS-022 item 12). The service is a pretend one with an invented library."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from app.local import tenancy  # noqa: E402
from app.local.connectors import catalog, client, executor, library  # noqa: E402
from app.local.connectors.services import Services  # noqa: E402
from app.local.connectors.supervisor import DEGRADED, OFF, OK, ConnectorError, Supervisor  # noqa: E402
from app.local.tools import builtin  # noqa: E402
from app.local.tools.runtime import CallContext  # noqa: E402
from tests.connectors.library_service import (  # noqa: E402
    BELL,
    INJECTION,
    NOTICE,
    TOKEN,
    LibraryService,
    approved_connectors,
)
from tests.test_connector_secrets import FakeKeys  # noqa: E402
from tests.voice.unit.tool_fakes import ToolPool, load_profile, settings  # noqa: E402

CTX = CallContext(session_id="s1", turn_id="t1", task_id="run-1")
QUESTION = "bell rung?"


@pytest.fixture
async def rig(monkeypatch):
    """rig(behaviour, token=) -> (app, service), the service running until the test ends."""
    monkeypatch.setattr(executor, "FIRST_CHECK_S", 30)
    made = []

    def start(behaviour="plain", *, token=TOKEN, mode="personal"):
        service = LibraryService(behaviour).__enter__()
        pool = ToolPool(privacy="offline")
        app = SimpleNamespace(pool=pool, state=SimpleNamespace(
            store=SimpleNamespace(pool=pool), settings=settings(), profile=load_profile(mode),
            connectors=Supervisor([], {}), secret_keys=None))
        monkeypatch.setattr(app.state.connectors, "state", lambda *_: (OFF, "not_configured"))
        monkeypatch.setattr(app.state.connectors, "usable", lambda *_: False)
        service.attach(app, token)
        made.append(service)
        return app, service

    yield start
    for service in made:
        service.__exit__()


async def ask(app, tool=builtin.BOOKS_PASSAGES, **args):
    return await executor.run(app, tool, args or {"query": QUESTION}, CTX)


def held(app) -> tuple[str, str]:
    return next(iter(app.state.connector_services.states("books")), None)


def forget_waits(app) -> None:
    for known in app.state.connector_services._known.values():
        known.waits.clear()


# -- what comes back ---------------------------------------------------------------


async def test_a_passage_comes_with_what_it_takes_to_cite_it(rig):
    app, _ = rig()
    done = await ask(app)
    assert done.executed and done.result["result_count"] == 1 and done.spec.untrusted_result
    (passage,) = json.loads(done.result["text"])["passages"]
    assert passage == {"document_id": 14, "title": "Lighthouse Keeping", "page": 17, "section": "The fog bell",
                       "words_matched": ["bell", "rung"], "text": BELL, "text_truncated": False}
    row = app.pool.tool_calls[-1]
    assert (row["connector"], row["status"], row["result_count"]) == ("books", "executed", 1)
    assert "bell" not in str(row)


async def test_books_details_and_pages(rig):
    app, _ = rig()
    found = json.loads((await ask(app, builtin.BOOKS_FIND, query="fog", limit=3)).result["text"])
    assert [(d["title"], d["year"], d["matched_by"]) for d in found["documents"]] == [("Notes on Fog", None, "name")]
    book = json.loads((await ask(app, builtin.BOOKS_DETAILS, document_id=14)).result["text"])
    assert book["chapters"][1] == {"title": "The fog bell", "page": 17} and book["summary_truncated"] is False
    read = await ask(app, builtin.BOOKS_PAGE, document_id=14, start_page=3, end_page=5)
    pages = json.loads(read.result["text"])
    assert [p["page"] for p in pages["pages"]] == [3, 4, 5] and pages["title"] == "Lighthouse Keeping"
    assert read.result["result_count"] == 3


async def test_no_passage_is_not_reported_as_no_book(rig):
    app, _ = rig()
    done = await ask(app, query="zebra crossings")
    answer = json.loads(done.result["text"])
    assert done.executed and answer["passages"] == [] and done.result["result_count"] == 0
    assert "does not show that no book covers it" in answer["note"] and builtin.BOOKS_FIND in answer["note"]


async def test_only_the_named_fields_are_kept_and_an_instruction_stays_data(rig):
    app, service = rig()
    done = await ask(app, query="stranger")
    assert INJECTION in done.result["text"] and json.loads(done.result["text"])["passages"][0]["text_truncated"]
    assert NOTICE not in done.result["text"] and INJECTION not in done.line
    service.answer = {"documents": [], "next_offset": None, "do_this": INJECTION}
    assert INJECTION not in (await ask(app, builtin.BOOKS_FIND, query="x")).result["text"]


def test_a_long_answer_is_cut_in_its_texts_and_says_so():
    row = {"document_id": 1, "title": "T", "page": 1, "section": "", "text": 'a "quoted"\n line ' * 900,
           "text_truncated": False, "words_matched": []}
    text, count = library.found_passages({"passages": [row | {"page": n} for n in range(10)], "next_offset": 10}, 20_000)
    answer = json.loads(text)
    assert len(text) <= 20_000 and count == len(answer["passages"]) == 10
    assert all(p["text_truncated"] for p in answer["passages"])


@pytest.mark.parametrize("answer", [None, [], {}, {"passages": None, "next_offset": None},
                                    {"passages": [{"title": "T"}], "next_offset": None},
                                    {"passages": [], "next_offset": "ten"}, {"passages": ["x"], "next_offset": None}])
def test_an_answer_of_another_shape_is_refused(answer):
    with pytest.raises(ValueError):
        library.found_passages(answer, 20_000)


async def test_an_answer_of_another_shape_fails_the_call(rig):
    app, service = rig()
    service.answer = {"passages": [{"page": INJECTION}]}
    done = await ask(app)
    assert (done.status, done.error_code) == ("failed", "bad_answer") and INJECTION not in done.line


# -- each failure is a state, a line, and not tried again unchanged ------------------


@pytest.mark.parametrize("behaviour,code,line", [
    ("401", "credential_refused", "Your library didn't accept its key. Please check it under Tools."),
    ("421", "wrong_address", "I can't find your library at its address."),
    ("404", "wrong_address", "I can't find your library at its address."),
    ("403", "refused", "I can't reach your library right now."),
    ("redirect", "redirected", "I can't reach your library right now."),
    ("429", "too_many_calls", "I've asked your library too often just now. Try again in a minute."),
    ("500", "stopped_answering", "I can't reach your library right now."),
])
async def test_what_the_service_refuses_is_a_code_and_our_own_line(rig, behaviour, code, line):
    app, service = rig(behaviour)
    done = await ask(app)
    assert (done.status, done.error_code, done.line) == ("failed", code, line)
    assert held(app) == (DEGRADED, code)
    sent = len(service.requests)
    assert (await ask(app)).error_code == code and len(service.requests) == sent       # not sent again
    assert builtin.BOOKS_FIND not in {s.name for s in await executor.offered(app)}
    assert not any("other" in what for _, what, _ in service.requests)


@pytest.mark.parametrize("said,code,line", [
    ("No document with that number is open to this connector", "not_found", "I can't find that one in your library."),
    ("The text of those pages is not in the library yet", "not_read_yet",
     "That one hasn't been read in full yet, so I can't open its pages."),
    ("Ask for at most 3 pages at a time", "too_many_pages", "I can't reach your library right now."),
    ("end_page comes before start_page", "bad_range", "I can't reach your library right now."),
    ("The library took too long to answer", "too_slow", "I can't reach your library right now."),
    (f"Something else. {INJECTION}", "tool_error", "I can't reach your library right now."),
])
async def test_an_error_of_a_tool_is_a_code_and_never_its_words(rig, said, code, line):
    app, service = rig()
    service.answer = said
    done = await ask(app, builtin.BOOKS_PAGE, document_id=14, start_page=1, end_page=1)
    assert (done.status, done.error_code, done.line) == ("failed", code, line)
    assert held(app) == (OK, OK)                             # the service works


async def test_too_many_calls_stops_every_tool_for_a_while(rig):
    app, service = rig()
    service.answer = "Too many calls in the last minute"
    assert (await ask(app)).error_code == "too_many_calls"
    service.answer, sent = None, len(service.requests)
    assert (await ask(app, builtin.BOOKS_FIND, query="fog")).error_code == "too_many_calls"
    assert len(service.requests) == sent and held(app) == (DEGRADED, "too_many_calls")
    forget_waits(app)
    assert (await ask(app, builtin.BOOKS_FIND, query="fog")).executed


async def test_a_used_up_allowance_stops_reading_and_leaves_finding(rig):
    app, service = rig()
    service.answer = "The daily allowance of book text for this connector is used up."
    assert (await ask(app)).line == "I've read as much from your library as it allows for one day."
    service.answer, before = None, service.calls()
    assert (await ask(app, builtin.BOOKS_DETAILS, document_id=14)).error_code == "allowance_used"
    assert service.calls() == before
    assert (await ask(app, builtin.BOOKS_FIND, query="fog")).executed
    names = {s.name for s in await executor.offered(app)}
    assert builtin.BOOKS_FIND in names and builtin.BOOKS_PASSAGES not in names


async def test_a_service_that_is_not_running_comes_back_by_itself(rig):
    app, service = rig()
    port = service.port
    service.__exit__()
    done = await ask(app)
    assert (done.error_code, done.line) == ("not_running", "Your library isn't running right now.")
    books = next(r for r in await executor.health(app) if r["name"] == "books")
    assert (books["state"], books["reason"]) == (DEGRADED, "not_running")
    with LibraryService(port=port):
        forget_waits(app)                                    # what the seconds do
        books = next(r for r in await executor.health(app) if r["name"] == "books")
        assert books["state"] == OK
        assert (await ask(app)).executed


async def test_a_slow_service_times_out_and_the_engine_moves_on(rig, monkeypatch):
    app, _ = rig("slow")
    connector, tool = executor._SERVED[builtin.BOOKS_PASSAGES]
    monkeypatch.setitem(executor._SERVED, builtin.BOOKS_PASSAGES,
                        (connector, SimpleNamespace(**vars(tool) | {"timeout_ms": 1_500})))
    began = time.monotonic()
    done = await ask(app)
    assert done.status == "timed_out" and time.monotonic() - began < 6
    assert held(app) == (DEGRADED, "timeout")


async def test_a_person_who_cancels_is_not_the_services_fault(rig):
    app, service = rig("slow")
    task = asyncio.create_task(ask(app))
    while not service.calls():
        await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert app.pool.tool_calls[-1]["status"] == "cancelled" and held(app) is None


async def test_a_huge_page_ends_the_visit(rig):
    app, _ = rig("huge")
    done = await ask(app, builtin.BOOKS_PAGE, document_id=14, start_page=1, end_page=1)
    assert (done.status, done.error_code) == ("failed", "result_too_large")


@pytest.mark.parametrize("behaviour,code", [("changed", "tool_changed"), ("wrong_tools", "tool_missing")])
async def test_a_tool_that_is_not_the_approved_one_is_refused(rig, behaviour, code):
    app, service = rig(behaviour)
    done = await ask(app, builtin.BOOKS_FIND, query="fog")
    assert (done.status, done.error_code) == ("refused", code) and service.calls() == []
    assert held(app) == (DEGRADED, code)
    if behaviour == "changed":
        assert (await ask(app)).executed                     # the others are as they were approved


# -- the credential and the address ---------------------------------------------------


async def test_what_is_sent_to_the_service(rig):
    app, service = rig()
    await ask(app)
    for _, _, headers in service.requests:
        assert headers["authorization"] == f"Bearer {TOKEN}" and headers["host"] == f"127.0.0.1:{service.port}"
        assert not {"origin", "cookie", "referer"} & set(headers)
        assert TOKEN not in str({k: v for k, v in headers.items() if k != "authorization"})
    assert not any(http == "GET" for http, _, _ in service.requests)


async def test_the_service_is_told_which_turn_asks_and_nothing_else_changes(rig):
    """Two identifiers in the protocol's own place beside the arguments. The tools are compared with the approved ones as before, and what the
    tool is given is the same to the letter."""
    from app.local import cause

    app, service = rig()
    assert (await ask(app)).executed
    with cause.because(cause.ASK, "0f8b6a52-0000-4000-8000-000000000001"):
        assert (await ask(app)).executed
    kept = [{k: v for k, v in (b or {}).items() if k in ("turn_id", "trace_id")} for b in service.beside]
    assert kept == [{}, {"turn_id": "0f8b6a52-0000-4000-8000-000000000001", "trace_id": "0f8b6a52000040008000000000000001"}]
    assert QUESTION not in str(service.beside) and service.asked[0] == service.asked[1]
    changed, other = rig("changed")
    with cause.because(cause.ASK, "0f8b6a52-0000-4000-8000-000000000001"):
        assert (await ask(changed, builtin.BOOKS_FIND, query="fog")).error_code == "tool_changed" and other.calls() == []


async def test_with_no_credential_nothing_is_sent(rig):
    app, service = rig(token=None)
    done = await ask(app)
    assert (done.error_code, service.requests) == ("no_secret", [])
    assert not any(s.name.startswith("books.") for s in await executor.offered(app))


async def test_a_new_credential_is_used_at_once(rig):
    app, service = rig(token="withdrawn")
    assert (await ask(app)).error_code == "credential_refused"

    async def read(_name):
        return TOKEN

    app.state.connector_services._read_secret = read
    assert (await ask(app)).executed


@pytest.mark.parametrize("mode", ["ideascribe", "senior_care", "classroom"])
async def test_the_other_products_never_reach_the_library(rig, mode):
    app, service = rig(mode=mode)
    assert (await ask(app)).status == "refused"
    await executor.health(app)
    assert service.requests == []


@pytest.mark.parametrize("address", [
    "http://192.0.2.7:8600/mcp", "http://example.com/mcp", "https://127.0.0.1:8600/mcp", "http://0.0.0.0:8600/mcp",
    "http://user:pw@127.0.0.1:8600/mcp", "http://127.0.0.1:8600/mcp?token=x", "ftp://127.0.0.1/mcp", "", "nonsense",
    "http://127.0.0.1:notaport/mcp"])
async def test_an_address_that_is_not_this_machine_is_never_connected_to(address, monkeypatch):
    loop = asyncio.get_running_loop()
    real = loop.getaddrinfo

    async def resolve(host, port, **kw):
        return ([(2, 1, 6, "", ("192.0.2.9", port))] if host == "example.com" else await real(host, port, **kw))

    monkeypatch.setattr(loop, "getaddrinfo", resolve)
    assert await client.loopback(address) is None

    async def read(_name):
        return TOKEN

    services = Services([c for c in approved_connectors() if c.service], {"books": address}, read)
    await services.check("books", None)
    assert await services.state("books", None) == (DEGRADED, "wrong_address")


async def test_a_name_with_one_address_elsewhere_is_refused(monkeypatch):
    async def resolve(host, port, **_kw):
        return [(2, 1, 6, "", ("127.0.0.1", port)), (2, 1, 6, "", ("192.0.2.9", port))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    assert await client.loopback("http://library.test:8600/mcp") is None


async def test_a_name_is_connected_to_at_the_address_that_was_checked():
    assert await client.loopback("http://localhost:8600/mcp") == ("http://127.0.0.1:8600/mcp", "localhost:8600")


async def test_nothing_of_the_credential_the_question_or_the_answer_reaches_a_log(rig, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    for behaviour in ("plain", "401", "redirect", "changed", "huge", "500"):
        app, service = rig(behaviour)
        await ask(app, query="a private bell question")
        await ask(app, builtin.BOOKS_PAGE, document_id=14, start_page=1, end_page=1)
    out = caplog.text + "".join(capfd.readouterr())
    assert "connectors: visited connector=books" in out and "reason=credential_refused" in out
    for never in (TOKEN, "private bell", BELL, INJECTION, NOTICE, "Lighthouse"):
        assert never not in out


async def test_it_talks_to_a_server_made_with_the_sdk_too(monkeypatch):
    """Event streams and sessions, which the pretend service does not use."""
    import socket
    import threading

    import uvicorn
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("sdk")

    @server.tool()
    def echo(words: str) -> dict[str, str]:
        return {"words": words}

    taken = socket.create_server(("127.0.0.1", 0))
    running = uvicorn.Server(uvicorn.Config(server.streamable_http_app(), log_config=None, timeout_graceful_shutdown=1))
    thread = threading.Thread(target=running.run, kwargs={"sockets": [taken]}, daemon=True)
    thread.start()
    try:
        while not running.started:
            await asyncio.sleep(0.02)
        async with client.open_service(f"http://127.0.0.1:{taken.getsockname()[1]}/mcp", TOKEN) as session:
            assert set(await session.list_tools()) == {"echo"}
            assert (await session.call("echo", {"words": "hi"}))[1] == {"words": "hi"}
    finally:
        running.should_exit = True
        await asyncio.to_thread(thread.join, 10)
        taken.close()


# -- the whole engine -------------------------------------------------------------------


async def test_the_credential_is_entered_once_and_read_from_the_encrypted_store(authed_client, monkeypatch):
    monkeypatch.setattr(executor, "FIRST_CHECK_S", 30)
    connectors = approved_connectors()
    monkeypatch.setattr(executor, "CONNECTORS", connectors)
    monkeypatch.setattr(executor, "_SERVED", {t.name: (c, t) for c in connectors for t in c.tools})
    monkeypatch.setenv("BOOKHOUND_MCP_TOKEN", TOKEN)              # not a place the engine looks
    app = authed_client._transport.app
    app.state.secret_keys = FakeKeys()

    async def library_state():
        tools = (await authed_client.get("/v1/tools")).json()["tools"]
        return next((t["state"], t["reasonCode"]) for t in tools if t["id"] == "book_library")

    with LibraryService() as service:
        app.state.settings.bookhound_url = service.url
        assert await library_state() == ("needs_setup", "no_secret") and service.requests == []
        put = await authed_client.put("/v1/connectors/books/secret", json={"secret": TOKEN})
        assert put.status_code == 200 and TOKEN not in put.text
        assert await library_state() == ("ready", None)
        assert (await ask(app)).executed
        async with app.state.store.pool.connection() as conn:
            row = await (await conn.execute("SELECT connector, status, args::text FROM tool_calls")).fetchone()
        assert row[:2] == ("books", "executed") and "bell" not in row[2]
        app.state.secret_keys.down = "keychain_unavailable"
        assert (await ask(app)).error_code == "keychain_unavailable"
        app.state.secret_keys.down = None
        assert (await authed_client.delete("/v1/connectors/books/secret")).status_code == 204
        assert (await ask(app)).error_code == "no_secret"


async def test_what_one_tenant_found_out_is_not_anothers():
    with LibraryService() as service:
        credentials = {"t_one": TOKEN, "t_two": "withdrawn"}

        async def read(_name):
            return credentials[tenancy.current_tenant()]

        services = Services([c for c in approved_connectors() if c.service], {"books": service.url}, read)
        tool = next(c for c in approved_connectors() if c.service).tools[0]
        with tenancy.tenant_scope("t_two"), pytest.raises(ConnectorError):
            await services.call("books", tool, {"query": "fog"}, "t_two", 15)
        with tenancy.tenant_scope("t_one"):
            assert not (await services.call("books", tool, {"query": "fog"}, "t_one", 15))[0]
            assert await services.state("books", "t_one") == (OK, OK)
        with tenancy.tenant_scope("t_two"):
            assert await services.state("books", "t_two") == (DEGRADED, "credential_refused")


def test_the_catalog_names_the_four_tools_of_the_connector():
    books = next(c for c in catalog.CONNECTORS if c.name == "books")
    assert {t.name: t.remote for t in books.tools} == {
        "books.find": "bookhound_find_documents", "books.details": "bookhound_get_document",
        "books.passages": "bookhound_search_passages", "books.page": "bookhound_read_pages"}
    assert books.env == () and books.module == "" and all(len(t.digest) == 64 for t in books.tools)
