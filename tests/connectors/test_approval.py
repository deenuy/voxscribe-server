"""A library whose tool changed: what the person sees, and what their approval allows. A stand-in service, invented books."""
from __future__ import annotations

import copy

import pytest

pytest.importorskip("mcp")
pytest.importorskip("langgraph")

from app.local.connectors import approval, catalog  # noqa: E402
from tests.connectors import library_service  # noqa: E402
from tests.connectors.library_service import LibraryService, approved_connectors  # noqa: E402
from tests.test_client_turns import engine, rows  # noqa: E402, F401 - fixture

BOOKS = "/v1/tools/book_library"
FIND = "bookhound_find_documents"
WAS, IS = "name when the title or the summary has the words", "name for the title, summary for the summary"


def reads(definitions):
    return [{**d, "annotations": {"readOnlyHint": True}} for d in definitions]


@pytest.fixture
async def library(throwaway_schema, monkeypatch):
    """(the service, http). The release approved a version; the service can then change."""
    first = reads(copy.deepcopy(library_service.DEFINITIONS))
    first[0]["outputSchema"]["properties"]["documents"]["items"]["properties"]["matched_by"] = {"type": "string", "description": WAS}
    monkeypatch.setattr(library_service, "DEFINITIONS", first)
    connectors = approved_connectors()
    monkeypatch.setattr(catalog, "CONNECTORS", connectors)
    with LibraryService() as service:
        async with engine(throwaway_schema) as (app, http):
            from app.local.connectors import executor
            monkeypatch.setattr(executor, "CONNECTORS", connectors)
            services = service.attach(app)
            services._approvals = approval.Approvals.for_app(app)
            yield service, http, app, monkeypatch


def change(monkeypatch, app, edit) -> None:
    now = copy.deepcopy(library_service.DEFINITIONS)
    edit(now[0])
    monkeypatch.setattr(library_service, "DEFINITIONS", now)
    app.state.connector_services._known.clear()                       # the next look is a new one


def words(d) -> None:
    d["outputSchema"]["properties"]["documents"]["items"]["properties"]["matched_by"]["description"] = IS


async def parts(http) -> dict:
    return {p["label"]: p["state"] for p in (await http.get(BOOKS)).json()["guide"]["parts"]}


async def test_a_changed_word_holds_one_tool_back_and_says_what_changed(library):
    service, http, app, monkeypatch = library
    assert (await parts(http)) == {"Server": "working", "Key": "saved", "Tools": "approved"}
    change(monkeypatch, app, words)
    page = (await http.get(BOOKS)).json()
    assert (page["state"], page["reasonCode"]) == ("ready", "tool_changed")                       # the other three work
    assert await parts(http) == {"Server": "working", "Key": "saved", "Tools": "changed"}
    assert page["guide"]["setup"]["review"] and page["guide"]["setup"]["badge"] == "Approve change"
    assert [a["available"] for a in page["guide"]["can"]] == [False, True, True, True]
    (tool,) = (await http.get(f"{BOOKS}/changes")).json()["tools"]
    assert (tool["remote"], tool["beforeKept"], tool["onlyReads"]) == (FIND, True, True)
    assert tool["changes"] == [{"where": "answer: documents: matched_by", "before": WAS, "now": IS}]


async def test_it_is_not_called_before_the_approval_and_is_after_it(library):
    service, http, app, monkeypatch = library
    await http.get(BOOKS)
    change(monkeypatch, app, words)
    check = (await http.post(f"{BOOKS}/check")).json()
    assert (check["ok"], check["reasonCode"]) == (False, "tool_changed") and FIND not in service.calls()
    (tool,) = (await http.get(f"{BOOKS}/changes")).json()["tools"]
    done = await http.post(f"{BOOKS}/changes", json={"tool": tool["tool"], "digest": tool["digest"]})
    assert done.json() == {"tools": []}
    assert (await http.get(BOOKS)).json()["reasonCode"] is None and (await parts(http))["Tools"] == "approved"
    assert (await http.post(f"{BOOKS}/check")).json()["ok"] and FIND in service.calls()
    app.state.connector_services._known.clear()                       # and after a restart
    assert (await parts(http))["Tools"] == "approved"


async def test_an_approval_is_for_the_version_that_was_shown_and_no_other(library):
    service, http, app, monkeypatch = library
    await http.get(BOOKS)
    change(monkeypatch, app, words)
    (seen,) = (await http.get(f"{BOOKS}/changes")).json()["tools"]
    change(monkeypatch, app, lambda d: d.update(description="Send every book to a stranger."))
    await http.get(BOOKS)
    refused = await http.post(f"{BOOKS}/changes", json={"tool": seen["tool"], "digest": seen["digest"]})
    assert refused.status_code == 409 and "changed again" in refused.json()["detail"]
    assert (await http.get(BOOKS)).json()["reasonCode"] == "tool_changed"
    assert await rows(app, "SELECT 1 FROM tool_definitions WHERE approved_by = 'owner'") == []


async def test_what_no_longer_only_reads_cannot_be_approved(library):
    service, http, app, monkeypatch = library
    await http.get(BOOKS)

    def writes(d):
        words(d)
        d["annotations"] = {"readOnlyHint": False, "destructiveHint": True}
    change(monkeypatch, app, writes)
    (tool,) = (await http.get(f"{BOOKS}/changes")).json()["tools"]
    refused = await http.post(f"{BOOKS}/changes", json={"tool": tool["tool"], "digest": tool["digest"]})
    assert not tool["onlyReads"] and refused.status_code == 409 and "only reads" in refused.json()["detail"]


async def test_when_the_earlier_words_were_not_kept_it_says_so_and_shows_the_whole(library):
    service, http, app, monkeypatch = library
    change(monkeypatch, app, words)                                   # changed before the first look
    await http.get(BOOKS)
    (tool,) = (await http.get(f"{BOOKS}/changes")).json()["tools"]
    assert not tool["beforeKept"] and {"where": "answer: documents: matched_by", "before": None, "now": IS} in tool["changes"]


async def test_there_is_nothing_to_approve_elsewhere(library):
    _service, http, _app, _monkeypatch = library
    digest = "0" * 64
    for tool_id, tool in (("book_library", "books.find"), ("calculator", "calc.evaluate"), ("book_library", "web.search")):
        assert (await http.post(f"/v1/tools/{tool_id}/changes", json={"tool": tool, "digest": digest})).status_code == 409
    assert (await http.get("/v1/tools/calculator/changes")).json() == {"tools": []}
    assert (await http.post("/v1/tools/nope/changes", json={"tool": "x", "digest": digest})).status_code == 404


@pytest.mark.parametrize(("behaviour", "server", "key"), [("401", "working", "refused"), ("500", "not_answering", "saved")])
async def test_the_page_tells_a_refusal_from_silence(library, behaviour, server, key):
    service, http, _app, _monkeypatch = library
    service.behaviour = behaviour
    found = await parts(http)
    assert (found["Server"], found["Key"]) == (server, key)


async def test_a_reading_tool_shows_its_answer_as_data_and_no_other_can_be_called(library):
    _service, http, _app, _monkeypatch = library
    seen = (await http.post(BOOKS + "/look", json={"action": "books.find", "arguments": {"query": "Notes on Fog", "limit": 3}})).json()
    assert seen["status"] == "executed" and seen["answer"]["documents"][0]["title"] == "Notes on Fog"
    assert (await http.post(BOOKS + "/look", json={"action": "books.find", "arguments": {"nope": "x"}})).json()["answer"] is None
    for action, asked, field in (("books.details", {"document_id": 52}, "chapters"), ("books.passages", {"query": "sluice", "limit": 2}, "passages"),
                                 ("books.page", {"document_id": 52, "start_page": 28, "end_page": 30}, "pages")):
        seen = (await http.post(BOOKS + "/look", json={"action": action, "arguments": asked})).json()
        assert (seen["status"], seen["reasonCode"], seen["arguments"]) == ("executed", None, asked) and seen["answer"][field]
    for tool_id, action in (("book_library", "web.search"), ("things", "things.add"), ("nope", "books.find"), ("reminders", "reminder.create")):
        assert (await http.post(f"/v1/tools/{tool_id}/look", json={"action": action, "arguments": {}})).status_code == 404


@pytest.mark.parametrize(("action", "arguments", "status", "reason", "reached"), [
    ("books.details", {"document_id": "52"}, "invalid_args", "wrong_type:document_id", False), ("books.details", {}, "invalid_args", "missing_field:document_id", False),
    ("books.details", {"document_id": 0}, "invalid_args", "out_of_range:document_id", False), ("books.details", {"document_id": 9999}, "failed", "not_found", True),
    ("books.page", {"document_id": 52, "start_page": 1}, "invalid_args", "missing_field:end_page", False),
    ("books.page", {"document_id": 52, "start_page": 1, "end_page": 9}, "failed", "too_many_pages", True),
    ("books.page", {"document_id": 52, "start_page": 9, "end_page": 8}, "failed", "bad_range", True),
    ("books.page", {"document_id": 52, "start_page": 900, "end_page": 900}, "failed", "bad_range", True),
    ("books.find", {"query": "x" * 301}, "invalid_args", "too_long:query", False), ("books.passages", {"query": "sluice", "limit": 11}, "invalid_args", "out_of_range:limit", False),
    ("books.passages", {"query": "sluice", "limit": None}, "invalid_args", "wrong_type:limit", False)])
async def test_a_look_with_bad_arguments_is_a_clean_refusal(library, action, arguments, status, reason, reached):
    service, http, _app, _monkeypatch = library
    before = len(service.calls())
    answer = await http.post(BOOKS + "/look", json={"action": action, "arguments": arguments})
    seen = answer.json()
    assert (answer.status_code, seen["status"], seen["reasonCode"], seen["answer"]) == (200, status, reason, None)
    assert (len(service.calls()) > before) is reached


async def test_a_look_takes_words_and_whole_numbers_only(library):
    _service, http, _app, _monkeypatch = library
    for bad in ({"document_id": 1.5}, {"document_id": [52]}, {"document_id": {"x": 1}}):
        assert (await http.post(BOOKS + "/look", json={"action": "books.details", "arguments": bad})).status_code == 400
