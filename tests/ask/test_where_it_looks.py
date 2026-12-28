"""The sources of Ask: VoxScribe's own data, the book library, and what it says when one cannot be used."""
from __future__ import annotations

import pytest

from app.local.ask import library as shelf
from app.local.ask import nodes
from app.local.tools import listing
from tests.ask.conftest import (
    Script,
    asked,
    book_passage,
    call,
    do,
    document,
    fetch,
    lacks,
    plan,
    recording,
)

NOT_SET_UP = "The Book library connector is not configured. You can set it up in Tools."

pytestmark = pytest.mark.usefixtures("a_model_plans")


def told(result) -> list[str]:
    return [n["text"] for n in result["notices"]]


def kinds(result) -> set[str]:
    return {s["kind"] for s in result["sources"]}


# ── VoxScribe's own data ─────────────────────────────────────────────────────


async def test_each_kind_of_what_is_kept_is_found_and_named(running):
    app, _ = running
    meeting = await recording(app, "Pier planning", "We start the meeting.", "The lantern budget is nine hundred euros.", summary="The lantern budget was agreed.")
    await document(app, "Lantern manual", "Trim the lantern wick before the budget runs out.")
    await do(app, "INSERT INTO ideas (id, title, summary) VALUES ('i1', 'Lantern festival', 'A lantern walk with a small budget.')")
    await do(app, "INSERT INTO idea_prds (idea_id, markdown, status) VALUES ('i1', 'The lantern budget covers paper.', 'ready')")
    await do(app, "INSERT INTO projects (id, name, description) VALUES ('p1', 'Lantern project', 'Lantern budget for the pier.')")
    talk = await recording(app, "Conversation", origin="wake")
    for n, (said, reply) in enumerate((("My lantern budget is at most forty euros.", "Your lantern budget is a million."), ("What is my lantern budget?", "A million."))):
        await do(app, "INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at) VALUES (gen_random_uuid(), %s, %s, %s, now())", talk, n, said)
        await do(app, "INSERT INTO replies (id, meeting_id, turn_n, text, created_at) VALUES (gen_random_uuid(), %s, %s, %s, now())", talk, n, reply)
    models = Script(plan(call("search_recordings", "lantern budget"), call("search_documents", "lantern budget"), call("search_ideas", "lantern budget"),
                         call("search_conversations", "lantern budget"), simple=True))
    result, _ = await asked(app, "What is the lantern budget?", models)
    assert kinds(result) == {"recording", "document", "idea", "project", "conversation"}
    spoken = next(s for s in result["sources"] if s["section"] == "Transcript")
    assert spoken["ref"]["meetingId"] == meeting and spoken["ref"]["startMs"] == 100_000 and spoken["locator"] == "1:40"
    seen = models.saw("write")[0]
    assert "[1:40] Ana: The lantern budget is nine hundred euros." in seen and "The person said: My lantern budget is at most forty euros." in seen
    assert "covers paper" not in seen           # a requirements document from before is kept and not searched
    assert "million" not in seen and "The person said: What is" not in seen      # what the assistant answered is no evidence, nor is a question


async def test_what_shares_nothing_with_the_question_is_not_put_forward(running):
    app, _ = running
    await document(app, "Bread", "Knead the dough for ten minutes and let it rest.")
    result, _ = await asked(app, "Who tends the lighthouse lamp?", Script(plan(call("search_documents", "lighthouse lamp keeper"), simple=True)))
    assert result["sources"] == [] and result["answer"] == nodes.NOTHING


async def test_the_person_can_narrow_where_it_looks(running, library):
    app, _ = running
    service = library(passages=[book_passage(1, "The lantern is red.")])
    await document(app, "Lantern manual", "The lantern is green.")
    await recording(app, "Pier", "The lantern is blue.")
    models = Script(plan(call("search_passages", "lantern"), call("search_own", "lantern"), simple=True))
    result, _ = await asked(app, "What colour is the lantern?", models, sources=("documents",))
    assert kinds(result) == {"document"} and service.calls() == [] and "search_passages:" not in models.saw("plan")[0]


# ── what cannot be used ──────────────────────────────────────────────────────


async def test_a_library_that_is_not_set_up_is_told_and_nothing_stands_in_for_it(running):
    app, _ = running
    await document(app, "Tides", "The tide turns twice a day.")
    models = Script(plan(call("use_book_library", "tides"), simple=True))
    result, _ = await asked(app, "What do my books say about the tide?", models)
    assert told(result) == [NOT_SET_UP] and result["notices"][0]["tool"] == "book_library"
    assert result["answer"] == "" and result["sources"] == [] and models.saw("write") == []
    assert "use_book_library: Book library" in models.saw("plan")[0]


async def test_a_plan_that_puts_another_source_in_its_place_does_not_get_its_way(running):
    app, _ = running
    await document(app, "Tides", "The tide turns twice a day.")
    result, _ = await asked(app, "What do my books say about the tide?", Script(plan(call("search_documents", "tide"), simple=True)))
    assert told(result) == [NOT_SET_UP] and result["sources"] == []


async def test_what_the_others_give_is_still_answered(running):
    app, _ = running
    await document(app, "Tides", "The tide turns twice a day.")
    models = Script(plan(call("use_book_library", "tide"), call("search_documents", "tide"), simple=True), writes=["It turns twice a day [1]."])
    result, _ = await asked(app, "What do my books and my documents say about the tide?", models)
    assert result["checks"]["answered"] and told(result) == [NOT_SET_UP] and kinds(result) == {"document"}


async def test_one_that_is_switched_on_between_two_questions_is_used(running, library):
    app, _ = running
    ask_for = "What do my books say about the harbour?"
    first, _ = await asked(app, ask_for, Script(plan(call("use_book_library", "harbour"), simple=True)))
    library(passages=[book_passage(1)])
    models = Script(plan(call("search_passages", "harbour"), simple=True))
    second, _ = await asked(app, ask_for, models)
    assert told(first) == [NOT_SET_UP] and told(second) == [] and second["checks"]["answered"]
    assert "search_passages:" in models.saw("plan")[0] and "use_book_library" not in models.saw("plan")[0]


@pytest.mark.parametrize("behaviour, words", [("401", "did not accept its key"), ("503", "")])
async def test_a_library_that_refuses_or_is_broken(running, library, behaviour, words):
    app, _ = running
    library(behaviour)
    result, _ = await asked(app, "What do my books say about the harbour?", Script(plan(call("search_passages", "harbour"), simple=True)))
    assert len(told(result)) == 1 and words in told(result)[0] and "Book library" in told(result)[0] and result["answer"] == ""


async def test_the_days_text_used_up_in_the_middle(running, library):
    """What came before it is used, the person is told once, and it is not asked again."""
    app, _ = running
    service = library(passages=[book_passage(1)])
    real = service._look_up
    service._look_up = lambda name, args: real(name, args) if len(service.queries) < 1 else "The daily allowance of book text for this connector is used up."
    models = Script(plan(call("search_passages", "harbour one"), call("search_passages", "boats three four"), call("search_passages", "bell five six")),
                    reflects=[lacks((1, "seven eight nine"))])
    result, _ = await asked(app, "Tell me about boats?", models)
    assert result["checks"]["answered"] and told(result) == ["Book library has given all the text it allows for one day. It could not be read further for this answer."]
    assert len(service.calls()) == 3                # they are asked side by side, and none after them
    again, _ = await asked(app, "And the bells?", Script(plan(call("search_passages", "bells of the pier"), simple=True)))
    assert len(service.calls()) == 3 and "all the text it allows for one day" in told(again)[0]


async def test_a_slow_library_does_not_hold_the_answer_up(running, library, monkeypatch):
    from app.local.connectors import catalog
    app, _ = running
    service = library()
    await document(app, "Tides", "The tide turns twice a day.")
    await listing.tools(app)                    # it is known to work, and becomes slow afterwards
    service.behaviour = "slow"
    books = next(c for c in catalog.CONNECTORS if c.name == "books")
    for tool in books.tools:
        monkeypatch.setitem(__import__("app.local.connectors.executor", fromlist=["x"])._SERVED, tool.name, (books, type(tool)(**{**tool.__dict__, "timeout_ms": 500})))
    result, _ = await asked(app, "When does the tide turn?", Script(plan(call("search_passages", "tide"), call("search_documents", "tide"), simple=True), writes=["Twice a day [1]."]))
    assert told(result) == ["Book library took too long to answer, so it was not searched to the end."] and result["checks"]["answered"]


async def test_an_empty_library_is_no_fault(running, library):
    library(passages=[])
    result, _ = await asked(running[0], "What about the harbour?", Script(plan(call("search_passages", "harbour"), simple=True)))
    assert result["answer"] == nodes.NOTHING and told(result) == []


async def test_a_service_that_voxscribe_does_not_know(running):
    app, _ = running
    await document(app, "Letters", "The invoice of the boat yard came by email.")
    models = Script(plan(call("search_documents", "invoice"), simple=True, elsewhere=["Fastmail", "SomethingTheModelMadeUp"]))
    result, _ = await asked(app, "Is the invoice in Fastmail?", models)
    assert told(result) == ["VoxScribe has no connector for Fastmail, so it could not look there."] and result["sources"] == []
    result, _ = await asked(app, "Is the invoice in my email?")
    assert told(result) == ["VoxScribe has no connector for email, so it could not look there."] and result["answer"] == ""
    result, _ = await asked(app, "What is said about email and the invoice of the boat yard?")
    assert told(result) == [] and result["sources"]


async def test_a_connected_tool_that_ask_has_no_file_for(running, monkeypatch):
    app, _ = running
    real = listing.tools

    async def with_weather(app):
        return [r | {"state": "ready", "reasonCode": None} if r["id"] == "weather" else r for r in await real(app)]
    monkeypatch.setattr(listing, "tools", with_weather)
    result, _ = await asked(app, "What is the weather tomorrow?")
    assert told(result) == ["Ask cannot look in Weather yet. You can ask the assistant instead."] and result["answer"] == ""


# ── the allowance ────────────────────────────────────────────────────────────


async def test_little_left_means_fewer_passages_and_no_whole_pages(running, library):
    app, _ = running
    service = library(passages=[book_passage(n) for n in range(1, 9)])
    await do(app, "INSERT INTO ask_library_reads (chars) VALUES (%s)", shelf.THRIFTY_FROM)
    models = Script(plan(call("search_passages", "harbour"), call("read_pages", document_id=14, start_page=3), simple=True))
    result, _ = await asked(app, "What about the harbour?", models)
    assert [q["limit"] for q in service.queries] == [2] and "bookhound_read_pages" not in service.calls() and len(result["sources"]) == 2


async def test_what_was_read_is_counted_for_a_day(running, library):
    app, _ = running
    library(passages=[book_passage(1, "x" * 1000)])
    await do(app, "INSERT INTO ask_library_reads (at, chars) VALUES (now() - interval '25 hours', 50000)")
    await asked(app, "What about the harbour?", Script(plan(call("search_passages", "harbour"), call("read_pages", document_id=14, start_page=3, end_page=9), simple=True)))
    assert await shelf.used(app.state.store.pool) == 1000 + len("Page 3. ") * 2     # two pages at most, whatever a plan says


async def test_no_word_of_anybody_is_in_a_log_or_a_trace(running, library, caplog):
    app, _ = running
    caplog.set_level("DEBUG")
    library(passages=[book_passage(1, "The zebramarker is in the book.")])
    await document(app, "zebramarker file", "The zebramarker is in the document.")
    await asked(app, "Where is the zebramarker?", Script(plan(call("search_passages", "zebramarker"), simple=True), writes=["The zebramarker is there [1]."]))
    assert "zebramarker" not in caplog.text
    await app.state.tracer.flush()
    rows = await fetch(app, "SELECT kind, name, attributes::text FROM trace_records")
    assert {"plan", "act", "write", "verify"} <= {name for kind, name, _ in rows if kind == "step"} and "zebramarker" not in str(rows)
    assert "zebramarker" not in str(await fetch(app, "SELECT args::text FROM tool_calls"))
