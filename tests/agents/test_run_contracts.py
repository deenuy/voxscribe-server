"""The pure parts of a run: limits, handoffs, replies, rules, saved state and the reviewer's checks."""
from __future__ import annotations

import json

import httpx
import pytest

from app.local.agents import delivery, models, replies, review, rules
from app.local.agents import state as s
from app.local.agents.budgets import MAXIMA, Limits, Used, limit_passed
from app.local.agents.handoff import Handoff, HandoffRefused, Provenance, check
from app.local.agents.roles import load_roles
from app.local.config import Config
from app.local.tools.spec import ToolSpec
from tests.agents.run_fakes import MAIL_TOOLS, record

ORIGIN = Provenance("t", "s1", "u1", "turn")


def test_limits_have_defaults_and_maximums():
    assert Limits.from_settings({}) == Limits() and 0 < Limits().tokens < MAXIMA["tokens"]
    assert Limits.from_settings({"tokens": 5000, "seconds": 60}).run_seconds("typed") == 60
    for name, most in MAXIMA.items():
        for bad in (0, most + 1):
            with pytest.raises(ValueError, match=name.upper()):
                Limits.from_settings({"tokens": 1000, name: bad})


def test_a_bad_limit_stops_the_engine_by_name(monkeypatch, capsys):
    monkeypatch.setenv("VOXSCRIBE_RUN_MAX_TOKENS", "900000")
    with pytest.raises(SystemExit):
        Config.from_env("/nonexistent")
    assert "VOXSCRIBE_RUN_MAX_TOKENS" in capsys.readouterr().err
    monkeypatch.setenv("VOXSCRIBE_RUN_MAX_TOKENS", "60000")
    assert Config.from_env("/nonexistent").run_limits == {"tokens": 60000}


@pytest.mark.parametrize("used, step, limit", [
    (Used(12, 0, 0, 0, 0), "model_call", "model_calls"), (Used(0, 8, 0, 0, 0), "tool_call", "tool_calls"),
    (Used(0, 0, 6, 0, 0), "handoff", "handoffs"), (Used(0, 0, 0, 0, 120), "step", "seconds"),
    (Used(0, 0, 0, 990, 0), "model_call", "tokens"), (Used(11, 7, 5, 900, 119), "model_call", None),
])
def test_a_step_that_would_pass_a_limit(used, step, limit):
    assert limit_passed(Limits(tokens=1000), used, step, origin="typed", tokens=50) == limit
    assert limit_passed(Limits(tokens=1000), Used(0, 0, 0, 0, 200), "step", origin="schedule") is None


def _handoff(**changes) -> dict:
    return {"run_id": "r", "parent_step": 1, "sender": "coordinator", "receiver": "writer", "task": "x", "context": (),
            "deadline": "2026-12-27T15:00:00+00:00", "depth": 2, "provenance": ORIGIN, "write_needs_approval": True} | changes


@pytest.mark.parametrize("changes, code", [
    ({"provenance": Provenance("other", "s1", "u1", "turn")}, "wrong_provenance"), ({"write_needs_approval": False}, "approval_waived"),
    ({"receiver": "coordinator"}, "cycle"), ({"sender": "writer", "receiver": "researcher"}, "not_permitted"), ({"depth": 3}, "too_deep"),
])
def test_a_handoff_that_breaks_a_rule(changes, code):
    with pytest.raises(HandoffRefused) as err:
        check(Handoff.from_record(_handoff(**changes)), roles=load_roles(), provenance=ORIGIN, path=("coordinator",), max_depth=2)
    assert err.value.code == code


def test_a_handoff_has_exactly_its_fields():
    whole = _handoff()
    check(Handoff.from_record(whole), roles=load_roles(), provenance=ORIGIN, path=("coordinator",), max_depth=2)
    for name in whole:
        with pytest.raises(HandoffRefused, match="missing_field"):
            Handoff.from_record({k: v for k, v in whole.items() if k != name})
    with pytest.raises(HandoffRefused, match="unknown_field"):
        Handoff.from_record(whole | {"note": "x"})


@pytest.mark.parametrize("text, read", [
    ("Lamps glow.", replies.Answer("Lamps glow.")),
    ("<think>use a tool {\"tool\": 1}</think>Lamps glow.", replies.Answer("Lamps glow.")),
    ('```json\n{"tool": "a.b", "args": {"x": 1}}\n```', replies.ToolRequest("a.b", {"x": 1})),
    ('Sure. {"tool": "a.b", "args": {}} Done.', replies.ToolRequest("a.b", {})),
    ('{"hand_to": "writer", "task": "x", "depth": 1}', replies.HandoffRequest("writer", {"task": "x", "depth": 1})),
    ('{"tool": "a.b"}', replies.Invalid("malformed_json")), ('{"tool": "a.b", "args": {}, "approved": true}', replies.Invalid("malformed_json")),
    ('{"answer": " Lamps glow. "}', replies.Answer("Lamps glow.")), ('{"answer": "x", "why": "y"}', replies.Invalid("malformed_json")),
    ('{"tool": "a.b", "args": {}', replies.Invalid("malformed_json")),
    ('[' * 5000 + '"tool"', replies.Invalid("malformed_json")), ("", replies.Answer("")),
])
def test_what_a_model_said(text, read):
    assert replies.read(text) == read


@pytest.mark.parametrize("words, sums", [
    ("work out 18 percent of 240 and split it three ways", ["18 % of 240", "(18 % of 240) / 3"]),
    ("What is 100 minus 10, then double it and add 5?", ["100 - 10", "(100 - 10) * 2", "((100 - 10) * 2) + 5"]),
    ("work out 18 percent of 240 and send it to someone", None), ("split it three ways", None),
])
def test_a_sum_in_steps_is_planned_by_rule(words, sums):
    plan = rules.plan(words)
    assert (plan and [c.args["expression"] for c in plan.calls]) == sums


@pytest.mark.parametrize("words, tool, query", [
    ("find a book about the history of tides in my library", "books.find", "the history of tides"),
    ("search my library for books on tides", "books.find", "tides"), ("what do my books say about grief?", "books.passages", "grief"),
])
def test_a_library_search_is_planned_by_rule(words, tool, query):
    [call] = rules.plan(words).calls
    assert (call.tool, call.args["query"]) == (tool, query)


@pytest.mark.parametrize(("words", "title"), [
    ("Who is the author for AI-Powered Search?", "AI-Powered Search"), ("who is the author of book AI-Powered Search?", "AI-Powered Search"),
    ("Find AI-Powered Search book", "AI-Powered Search"), ("hey vox, find the book called Notes on Fog", "Notes on Fog"),
    ("who wrote the book Dune", "Dune"), ("do I have the book Dune?", "Dune"), ("who are the authors of Notes on Fog", "Notes on Fog"),
])
def test_a_book_that_is_named_is_looked_for_by_its_title(words, title):
    plan = rules.plan(words)
    assert (plan.kind, plan.calls[0].tool, plan.calls[0].args["query"]) == (rules.LIBRARY, "books.find", title)


@pytest.mark.parametrize("words", ["who wrote Hamlet", "find a book about tides", "find a restaurant", "book a table", "find me a good book",
                                   "who is the president", "add an appointment to book a flight", "I read a book"])
def test_other_questions_are_not_about_a_named_book(words):
    assert rules.titled(words) is None


@pytest.mark.parametrize("request_, names", [
    ("archive the newsletters in my inbox", ["mail.archive", "mail.search"]), ("which mails came today", ["mail.search"]),
    ("delete the newsletters in my inbox", ["mail.trash", "mail.search"]), ("what is on my calendar", ["calendar.events"]),
    ("archive everything", []), ("who won the cup", []),
])
def test_the_request_alone_decides_which_tools_a_run_may_use(request_, names):
    assert [t.name for t in rules.permitted(request_, map(ToolSpec.from_record, MAIL_TOOLS))] == names


def test_state_is_read_back_as_it_was_and_only_so():
    state = s.RunState("tool", "researcher", "x", pending={"id": "1", "tool": "a.b", "args": {}, "say": "", "retried": False})
    assert s.decode(s.encode(state)) == state
    for change in ({"version": 2}, {"used_s": True}, {"path": [1]}, {"extra": 1}, {"pending": {"id": "1"}}):
        with pytest.raises(s.StateUnreadable):
            s.decode(json.loads(s.encode(state)) | change)


@pytest.mark.parametrize("text", ["the password is hunter2", "card 4111 1111 1111 1111", "key sk-abcdefghijklmnop1234"])
def test_a_secret_is_never_proposed_or_given(text):
    spec = ToolSpec.from_record(record("web.search", {"query": None}))
    assert review.check_proposal(spec, {"query": text}, request="x", read=[], asked_for=True) == review.SECRET
    assert review.tidy([text, "Lamps glow."], "x") == ["Lamps glow."]


def test_a_contact_is_given_when_the_person_asked_for_it():
    line = "Their number is 555 010 4477."
    assert review.tidy([line], "what is the phone number of the lamp shop") == [line]
    assert review.tidy([line], "when does the lamp shop open") == []


def test_what_is_spoken_of_a_page_is_short():
    page = ["This is page 3 of Notes on Fog.", "A line that never ends " * 100 + "."]
    spoken = delivery._spoken(page)
    assert len(spoken) < delivery.SPOKEN_CHARS + 40 and spoken.endswith(delivery.MORE_IN_APP)
    assert delivery._spoken(["One.", "Two."]) == "One. Two." and delivery._spoken(["1.", "2.", "3.", "4."]) == f"1. 2. 3. {delivery.MORE_IN_APP}"


def test_the_name_of_software_is_no_web_address():
    lines = ["You have ASP.NET Core at Sea and Socket.IO by Hand.", "See harbour.net for more."]
    assert review.tidy(lines, "which books do I have") == lines[:1]


@pytest.mark.parametrize("host, model, local", [
    ("http://127.0.0.1:11434", "gemma4:12b", True), ("localhost:11434", "x", True), ("http://[::1]:11434", "x", True),
    ("http://192.0.2.7:11434", "x", False), ("https://models.example", "x", False), ("http://127.0.0.1:11434", "big:120b-cloud", False),
])
async def test_a_model_that_is_not_on_this_machine_is_not_called(host, model, local):
    sent = []

    def answer(request):
        sent.append(request)
        return httpx.Response(200, json={"message": {"content": "ok"}, "prompt_eval_count": 3, "eval_count": 1})

    client = models.LocalModel(Config(ollama_host=host))
    client.transport = httpx.MockTransport(answer)
    if local:
        assert await client.complete(model, [], max_tokens=5, timeout_s=5) == models.Completion("ok", 3, 1)
        assert "tools" not in json.loads(sent[0].content)           # no tool is ever bound to the model
    else:
        with pytest.raises(models.ModelFailed, match="not_local"):
            await client.complete(model, [], max_tokens=5, timeout_s=5)
        assert sent == []


@pytest.mark.parametrize("model", ["llama3.2", "llama3.2:latest", "LLAMA3.2"])
async def test_a_run_never_takes_the_model_that_answers_the_person(model):
    sent = []
    client = models.LocalModel(Config(voice_reply_model="llama3.2"))
    client.transport = httpx.MockTransport(lambda request: sent.append(request))
    with pytest.raises(models.ModelFailed, match="reserved_for_voice"):
        await client.complete(model, [], max_tokens=5, timeout_s=5)
    assert sent == []


async def test_a_model_that_cannot_be_held_to_a_shape_is_asked_for_it_in_words():
    """Seen on 2026-12-28: the model server answered 501 to every step of every run, and each run failed."""
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        if "format" in sent[-1]:
            return httpx.Response(501, json={"error": "structured output is unavailable"})
        return httpx.Response(200, json={"message": {"content": '```json\n{"answer": "four"}\n```'}})

    client = models.LocalModel(Config())
    client.transport = httpx.MockTransport(answer)
    form = {"type": "object", "properties": {"answer": {"type": "string"}}}
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "from outside"}]
    done = await client.complete("some-model", messages, max_tokens=5, timeout_s=5, form=form)
    assert replies.read(done.text) == replies.Answer("four")
    assert [m["role"] for m in sent[1]["messages"]] == ["system", "system", "user"]
    assert json.dumps(form, separators=(",", ":")) in sent[1]["messages"][1]["content"]
    assert len(messages) == 2

    await client.complete("some-model", messages, max_tokens=5, timeout_s=5, form=form)
    assert len(sent) == 3                               # it is not tried with the shape again
    await client.complete("some-model", messages, max_tokens=5, timeout_s=5)
    assert len(sent[3]["messages"]) == 2                # and nothing is added to a call without a shape


async def test_another_501_is_a_failure():
    client = models.LocalModel(Config())
    client.transport = httpx.MockTransport(lambda _: httpx.Response(501))
    for form in (None, {"type": "object"}):
        with pytest.raises(models.ModelFailed, match="status_501"):
            await client.complete("some-model", [], max_tokens=5, timeout_s=5, form=form)
