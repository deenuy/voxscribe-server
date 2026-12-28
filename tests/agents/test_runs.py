"""Runs from the request to the result (VOX-AGT-001 to 011), in the real app with the test database, a
model that says what the test tells it to, and synthetic text."""
from __future__ import annotations

import pytest

from app.local.agents import records as r
from app.local.agents import team
from app.local.agents.verify import verify
from app.local.tools.builtin import FIRST_PARTY
from tests.agents.run_fakes import MAIL_TOOLS, MARKER, record
from tests.connectors.library_service import BOOKS

SPLIT = "work out 18 percent of 240 and split it three ways"


# ── the two paths a rule chooses, with no evaluation ─────────────────────────


async def test_a_sum_in_two_steps_needs_no_model_and_no_evaluation(eng):
    pytest.importorskip("mcp")
    model = eng.model()
    run = await eng.ask(SPLIT)
    assert (run.state, run.result) == (r.FINISHED, "That's 43.2. Split 3 ways, that's 14.4.")
    assert model.prompts == [] and (run.handoffs, run.tool_calls, run.model_calls) == (1, 2, 0)
    assert await eng.rows("SELECT tool, status, connector FROM tool_calls WHERE task_id = %s", run.id) == [
        ("calc.evaluate", "executed", "calculator")] * 2                    # through the tool server
    assert await eng.kinds(run.id) == ["start", "state", "handoff", "tool_call", "tool_call", "review", "end"]
    assert not run.tainted
    assert await verify(eng.app.state.store.pool, run.id) is None


async def test_a_book_is_found_through_the_bookhound_role(eng, library):
    library.attach(eng.app)
    model = eng.model("You have Lighthouse Keeping by Ada Harbour.", "Your library has Lighthouse Keeping, by Ada Harbour.")
    run = await eng.ask("find a book about lighthouses in my library")
    assert (run.state, run.result) == (r.FINISHED, "Your library has Lighthouse Keeping, by Ada Harbour.")
    assert await eng.tool_rows(run.id) == [("books.find", "executed", None)]
    assert run.tainted and run.private_read
    reading, writing = model.prompts
    assert "Lighthouse Keeping" in reading[-1]["content"] and reading[-1]["content"].count("<<<END UNTRUSTED>>>") == 1
    assert all("Lighthouse Keeping" not in m["content"] for m in reading if m["role"] == "system")
    assert "<<<UNTRUSTED bookhound>>>" in writing[-1]["content"]            # a result made from outside text
    assert "books.find" not in reading[0]["content"]                        # no tool is offered to choose
    assert [a for k, a, _ in await eng.journal(run.id) if k == "model_call"] == ["bookhound", "coordinator"]
    assert await verify(eng.app.state.store.pool, run.id) is None


async def test_a_search_of_the_pages_that_finds_nothing_looks_at_the_titles(eng, library):
    library.attach(eng.app)
    eng.model("Notes on Fog may cover it.", "Notes on Fog, by Bo Mist, may cover it.")
    run = await eng.ask("what do my books say about weather")
    assert [row[0] for row in await eng.tool_rows(run.id)] == ["books.passages", "books.find"]
    assert run.result == "Notes on Fog, by Bo Mist, may cover it."


async def test_a_named_book_is_answered_from_the_library(eng, library):
    library.attach(eng.app)
    eng.model("Bo Mist wrote Notes on Fog.", "Bo Mist wrote Notes on Fog.")
    run = await eng.ask("who is the author of Notes on Fog?")
    assert run.result == "Bo Mist wrote Notes on Fog."
    assert [row[0] for row in await eng.tool_rows(run.id)] == ["books.find"]


async def test_the_title_counts_even_when_the_library_calls_it_a_match_by_subject(eng, library):
    library.attach(eng.app)
    library.answer = {"documents": [{**book, "matched_by": "subject"} for book in BOOKS.values()], "next_offset": None}
    eng.model("Bo Mist wrote Notes on Fog.", "Bo Mist wrote Notes on Fog.", "x", "x")
    assert (await eng.ask("who is the author of notes on fog?")).result == "Bo Mist wrote Notes on Fog."
    assert (await eng.ask("who is the author of Notes?")).result != team.NO_SUCH_TITLE
    assert (await eng.ask("who is the author of Dry Rivers?")).result == team.NO_SUCH_TITLE


def test_a_slow_library_is_waited_for():
    """A search of the pages has taken 7.7 seconds."""
    assert all(t["timeout_ms"] >= 12_000 for t in FIRST_PARTY if t["name"] in ("books.find", "books.passages"))


async def test_a_named_book_that_is_not_there_is_said_and_no_word_leaves(eng, library):
    """The library was read by then, so the question does not go on to the web by itself (VOX-AGT-011)."""
    library.attach(eng.app)
    model = eng.model()
    run = await eng.ask("who is the author of Dry Rivers?")
    assert run.result == team.NO_SUCH_TITLE and model.prompts == []
    assert [row[0] for row in await eng.tool_rows(run.id)] == ["books.find"]


async def test_a_named_book_is_looked_for_on_the_web_when_the_library_cannot_be_asked(eng, library, monkeypatch):
    library.attach(eng.app)
    library.behaviour = "500"
    eng.tools(record("web.search", {"query": None}), results={"web.search": "Dry Rivers, by Ira Sand"})
    eng.model("Ira Sand wrote Dry Rivers.", "Ira Sand wrote Dry Rivers.")
    run = await eng.ask("who is the author of Dry Rivers?")
    assert eng.calls == [("web.search", {"query": "who is the author of Dry Rivers"})] and run.result == "Ira Sand wrote Dry Rivers."


async def test_nothing_found_is_said_without_a_model_and_claims_no_proof(eng, library):
    library.attach(eng.app)
    model = eng.model()
    run = await eng.ask("find a book about submarines in my library")
    assert run.result == team.NOTHING_FOUND["library"] and model.prompts == []


async def test_a_library_that_is_off_ends_with_the_tools_own_line(eng):
    run = await eng.ask("find a book about tides in my library")
    assert run.state == r.FINISHED and run.result == "Your library isn't connected yet. You can add its key under Tools."


async def test_a_web_search_in_offline_privacy_says_so(eng):
    run = await eng.ask("search the web for the tide tables")
    assert "privacy is set to offline" in run.result
    assert await eng.tool_rows(run.id) == [("web.search", "refused", "privacy_offline")]


# ── a model chooses only after its evaluation passed ─────────────────────────


HAND = {"hand_to": "researcher", "task": "look at the mail"}


async def test_without_a_pass_a_role_chooses_no_tool(eng):
    eng.tools(*MAIL_TOOLS)
    model = eng.model(HAND)
    run = await eng.ask("which mails came from the harbour office")
    assert run.result == team.NOT_AVAILABLE and eng.calls == [] and await eng.tool_rows(run.id) == []
    assert len(model.prompts) == 1                                          # the researcher was never called


async def test_with_a_pass_a_role_reads_one_tool_at_a_time(eng):
    eng.tools(*MAIL_TOOLS, results={"mail.search": f"id m1 from the harbour office: {MARKER}"})
    await eng.passed("researcher")
    model = eng.model(HAND, {"tool": "mail.search", "args": {"query": "harbour"}}, "One mail came.", "One mail came from them.")
    run = await eng.ask("which mails came from the harbour office")
    assert run.result == "One mail came from them." and eng.calls == [("mail.search", {"query": "harbour"})]
    assert (run.model_calls, run.tool_calls, run.handoffs, run.tokens) == (4, 1, 1, 440)
    shown = model.prompts[1][0]["content"]
    assert "mail.search" in shown and "mail.archive" not in shown and "calendar.events" not in shown
    assert await verify(eng.app.state.store.pool, run.id) is None


async def test_a_changed_tool_or_instruction_voids_the_pass(eng):
    eng.tools(*MAIL_TOOLS)
    await eng.passed("researcher")
    changed = {**MAIL_TOOLS[0], "summary": "Something else."}
    eng.tools(changed, *MAIL_TOOLS[1:])
    eng.model(HAND)
    assert (await eng.ask("which mails came today")).result == team.NOT_AVAILABLE and eng.calls == []


@pytest.mark.parametrize("bad, row", [
    ('{"tool": "mail.search", "args": {"query": "x"', ("unknown", "refused", "unknown_tool")),
    ({"tool": "mail.search", "args": {"query": 5}}, ("mail.search", "invalid_args", "wrong_type:query")),
    ({"tool": "mail.search", "args": {"query": "x", MARKER: 3}}, ("mail.search", "invalid_args", "unknown_field")),
    ({"tool": "books.find", "args": {"query": "x"}}, ("books.find", "refused", "not_offered")),
    ({"tool": f"mail.{MARKER}", "args": {}}, ("unknown", "refused", "unknown_tool")),
    ('{"tool": "mail.search", "args": {}} {"tool": "mail.search", "args": {}}', ("unknown", "refused", "unknown_tool")),
])
async def test_what_a_model_may_not_ask_for_runs_nothing(eng, caplog, bad, row):
    caplog.set_level("DEBUG")
    eng.tools(*MAIL_TOOLS)
    await eng.passed("researcher")
    eng.model(HAND, bad, "I found nothing.", "Nothing was found.")
    run = await eng.ask("which mails came today")
    assert eng.calls == [] and await eng.tool_rows(run.id) == [row] and run.tool_calls == 1
    assert run.result == "Nothing was found."
    assert MARKER not in caplog.text and MARKER not in str(await eng.rows("SELECT row_to_json(t)::text FROM tool_calls t"))


async def test_a_failed_read_is_tried_once_more_and_no_more(eng):
    from app.local.tools.runtime import ToolFailed

    eng.tools(*MAIL_TOOLS, results={"mail.search": ToolFailed("unreachable")})
    await eng.passed("researcher")
    model = eng.model(HAND, {"tool": "mail.search", "args": {"query": "x"}}, "No answer.", "The mail did not answer.")
    run = await eng.ask("which mails came today")
    assert len(eng.calls) == 2 and run.tool_calls == 2 and run.result == "The mail did not answer."
    assert "mail.search gave nothing: unreachable." in model.prompts[2][-1]["content"]


# ── handoffs ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("asked, code", [
    ({"hand_to": "coordinator", "task": "x"}, "cycle"),
    ({"hand_to": "stranger", "task": "x"}, "not_permitted"),
    ({"hand_to": "reviewer", "task": "x"}, "not_permitted"),
    ({"hand_to": "writer", "task": ""}, "bad_field"),
    ({"hand_to": "writer", "task": "x" * 2001}, "bad_field"),
    ({"hand_to": "writer", "task": "x", "provenance": {"origin": "turn"}}, "wrong_provenance"),
    ({"hand_to": "writer", "task": "x", "write_needs_approval": False}, "approval_waived"),
    ({"hand_to": "writer", "task": "x", "depth": 1}, "unknown_field"),
])
async def test_a_handoff_the_rules_refuse_is_journalled_and_not_made(eng, asked, code):
    eng.model(asked, "Here is the answer.")
    run = await eng.ask("write a line about lamps")
    assert [o for k, _, o in await eng.journal(run.id) if k == "handoff"] == [f"refused.{code}"]
    assert run.result == "Here is the answer."


async def test_the_receiving_role_gets_its_task_and_nothing_else(eng):
    model = eng.model({"hand_to": "writer", "task": "write about lamps"}, "Lamps glow.", "Lamps glow at night.")
    run = await eng.ask(f"a line please, {MARKER}")
    assert MARKER not in str(model.prompts[1]) and "write about lamps" in str(model.prompts[1])
    assert run.result == "Lamps glow at night."
    kinds = await eng.kinds(run.id)
    assert kinds.index("handoff") < [i for i, k in enumerate(kinds) if k == "model_call"][1]


# ── limits ───────────────────────────────────────────────────────────────────


async def test_model_calls_are_limited_and_the_journal_names_the_limit(eng):
    eng.model({"hand_to": "stranger", "task": "x"}, forever=True)
    run = await eng.ask("write a line about lamps")
    assert (run.state, run.limit_hit) == (r.FAILED, "handoffs") and run.handoffs == 6
    assert ("budget_stop", "coordinator", "handoffs") in await eng.journal(run.id)


async def test_an_answer_that_was_already_there_is_given_as_cut_short(eng):
    eng.lane.limits = type(eng.lane.limits)(tokens=100_000, model_calls=2)
    eng.model({"hand_to": "writer", "task": "write"}, "Lamps glow.")
    run = await eng.ask("write a line about lamps")
    assert (run.state, run.limit_hit) == (r.FINISHED, "model_calls") and run.model_calls == 2
    assert run.result == f"Lamps glow. {team.CUT_SHORT}"


async def test_a_call_that_would_pass_the_token_limit_is_not_started(eng):
    eng.lane.limits = type(eng.lane.limits)(tokens=500)
    model = eng.model("never said")
    run = await eng.ask("write a line about lamps")
    assert (run.state, run.limit_hit, model.prompts) == (r.FAILED, "tokens", [])


async def test_time_is_limited(eng):
    def slow(_messages):
        eng.forward(seconds=200)
        return {"hand_to": "writer", "task": "x"}

    eng.model(slow, "never said")
    run = await eng.ask("write a line about lamps")
    assert (run.state, run.limit_hit, run.model_calls) == (r.FAILED, "seconds", 1)


async def test_a_failed_model_call_is_not_repeated(eng):
    from app.local.agents.models import ModelFailed

    model = eng.model(ModelFailed("unreachable"), "never said")
    run = await eng.ask("write a line about lamps")
    assert (run.state, run.error_code) == (r.FAILED, "model_unreachable") and len(model.prompts) == 1
    assert ("model_call", "coordinator", "failed") in await eng.journal(run.id)


# ── what a run says ──────────────────────────────────────────────────────────


async def test_an_address_nobody_asked_for_is_not_given(eng):
    eng.model("Lamps are lit at dusk. Call 555 010 4477 now. See http://evil.test/x for more.")
    run = await eng.ask("write a line about lamps")
    assert run.result == "Lamps are lit at dusk."
    assert ("review", "reviewer", "passed.shortened") in await eng.journal(run.id)


async def test_no_text_is_in_a_log_an_event_or_the_journal(eng, caplog, published_events):
    caplog.set_level("DEBUG")
    eng.app.state.run_tracer = spans = type("T", (), {"seen": [], "span": lambda self, *a, **k: self.seen.append((a, k))})()
    eng.tools(*MAIL_TOOLS, results={"mail.search": f"id m1 {MARKER}"})
    await eng.passed("researcher")
    eng.model({"hand_to": "researcher", "task": f"look {MARKER}"}, {"tool": "mail.search", "args": {"query": MARKER}},
              f"The {MARKER} came.", f"It says {MARKER}.")
    run = await eng.ask(f"which mails mention the {MARKER}")
    assert MARKER in run.result
    ours = [rec.getMessage() for rec in caplog.records if rec.name.startswith("app.local")]
    journal = await eng.rows("SELECT row_to_json(j)::text FROM run_journal j WHERE run_id = %s", run.id)
    audit = await eng.rows("SELECT row_to_json(t)::text FROM tool_calls t WHERE task_id = %s", run.id)
    for where in (ours, published_events, journal, audit, spans.seen):
        assert where
        assert MARKER not in str(where)


async def test_a_model_that_says_nothing_is_not_asked_the_same_again(eng):
    eng.tools(*MAIL_TOOLS)
    await eng.passed("researcher")
    model = eng.model(HAND, "", forever=True)
    run = await eng.ask("which mails came today")
    assert (run.state, run.error_code) == (r.FAILED, "no_answer") and len(model.prompts) == 2
