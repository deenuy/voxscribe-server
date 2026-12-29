"""GET /v1/quality/conversations: the row of a conversation, its answers, the filters, the words that never leave, and off
means off. Made-up questions and calls only, in the test database."""
from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.local.routers import quality
from tests.quality.conftest import ANSWER, COMMENT, MARKER, STATEMENT, call, question

NOON = datetime(2027, 1, 20, 17, tzinfo=UTC)


def answer(**changes) -> dict:
    """One question as the store reads it (made up)."""
    return {**dict(id=str(uuid.uuid4()), question="a made-up question", at=NOON, ms=1000, kind="lookup", routine=False,
                   tokens_in=100, tokens_out=10, calls=1, calls_failed=0, estimated=False, claims=4, supported=4, failure="none",
                   vote=0, reasons=[], memory=False, trace=uuid.uuid4().hex, trace_status="ok", unanswered=False, finished=True),
            **changes}


def test_a_row_adds_up_its_answers_and_never_averages_one_bad_one_away():
    row = quality._conversation("c", [answer(claims=20, supported=20, vote=1),
                                      answer(claims=1, supported=0, failure="unsupported", vote=-1, ms=5000, tokens_in=100, tokens_out=20),
                                      answer(claims=None, supported=None, ms=None, calls=0, tokens_in=None, tokens_out=None)])
    assert (row.answers, row.tokensIn, row.tokensOut, row.claims, row.supported) == (3, 200, 30, 21, 20)
    assert (row.slowest, row.up, row.down, row.failures) == (5000, 1, 1, ["unsupported"])


def test_no_recorded_call_means_no_tokens_at_all_not_zero():
    row = quality._conversation("c", [answer(calls=0, tokens_in=None, tokens_out=None)])
    assert (row.tokensIn, row.tokensOut) == (None, None)


def test_off_means_off_with_no_setting_or_outside_the_personal_product(monkeypatch):
    on = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(quality_dashboard=True))))
    off = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(quality_dashboard=False))))
    monkeypatch.setattr(quality, "product_mode", lambda app: "personal")
    assert quality._on(on) and not quality._on(off)
    monkeypatch.setattr(quality, "product_mode", lambda app: "senior_care")
    assert not quality._on(on)


async def test_the_row_counts_its_questions_and_its_calls_once_each(running):
    app, http = running
    first = await question(app, thread=None, ago_minutes=10, good=True)
    second = await question(app, thread=first, ago_minutes=9, good=False, reasons=["inaccurate"],
                            checks={"answered": True, "claims": 2, "supported": 1, "unsupported": [{"text": STATEMENT, "reason": "x"}], "complete": True})
    lone = await question(app, ago_minutes=1, answered=False, checks={})
    await call(app, first, tokens_in=100, tokens_out=10)
    await call(app, first, tokens_in=50, tokens_out=5, estimated=True)
    seen = (await http.get("/v1/quality/conversations")).json()
    assert (seen["state"], seen["total"]) == ("on", 2)
    newest, older = seen["conversations"]
    assert newest["id"] == lone and newest["failures"] == ["running"] and (newest["tokensIn"], newest["up"]) == (None, 0)
    row = older
    assert (row["id"], row["answers"]) == (first, 2)
    assert (row["tokensIn"], row["tokensOut"], row["estimated"]) == (150, 15, True), "two calls of the first question, each counted once"
    assert (row["claims"], row["supported"], row["up"], row["down"], row["failures"]) == (4, 3, 1, 1, ["unsupported"])
    up, down = row["list"]
    assert (up["tokensIn"], up["calls"], up["vote"]) == (150, 2, 1)
    assert (down["tokensIn"], down["calls"], down["reasons"]) == (None, 0, ["inaccurate"])


async def test_filters_choose_conversations_and_their_figures_still_count_everything(running):
    app, http = running
    bad = await question(app, ago_minutes=10, good=False, checks={"answered": True, "claims": 2, "supported": 1, "complete": True,
                                                                 "unsupported": [{"text": STATEMENT, "reason": "x"}]})
    await question(app, ago_minutes=5, good=True)
    down = (await http.get("/v1/quality/conversations?show=down")).json()
    look = (await http.get("/v1/quality/conversations?show=look")).json()
    assert [c["id"] for c in down["conversations"]] == [bad] == [c["id"] for c in look["conversations"]]
    assert down["total"] == 1 and down["conversations"][0]["answers"] == 1


async def test_a_conversation_opened_by_one_question_shows_only_its_thread(running):
    app, http = running
    one = await question(app, ago_minutes=10)
    await question(app, ago_minutes=5)
    seen = (await http.get(f"/v1/quality/conversations?run={one}")).json()
    assert [c["id"] for c in seen["conversations"]] == [one]


async def test_the_answer_the_statements_and_the_comment_never_leave_only_the_question_does(running):
    app, http = running
    await question(app, ago_minutes=3, good=False, reasons=["too_long"],
                   checks={"answered": True, "claims": 2, "supported": 1, "complete": True, "unsupported": [{"text": STATEMENT, "reason": "x"}]})
    text = (await http.get("/v1/quality/conversations")).text
    assert MARKER in text, "the question is shown, as the owner's page shows it"
    for secret in (ANSWER, COMMENT, STATEMENT):
        assert secret not in text, f"{secret} must never leave the engine"


async def test_a_question_that_nobody_checked_is_not_checked_not_passed(running):
    app, http = running
    await question(app, ago_minutes=3, checks={})
    row = (await http.get("/v1/quality/conversations")).json()["conversations"][0]
    assert row["list"][0]["failure"] == "not_checked" and row["list"][0]["claims"] is None
    assert row["claims"] == 0 and row["failures"] == ["not_checked"]


async def test_off_lists_nothing_and_says_so(running):
    app, http = running
    await question(app, ago_minutes=3)
    app.state.settings = dataclasses.replace(app.state.settings, quality_dashboard=False)
    seen = (await http.get("/v1/quality/conversations")).json()
    assert (seen["state"], seen["total"], seen["conversations"]) == ("off", 0, [])


@pytest.mark.parametrize("bad", ["show=everything", "offset=-1", "run=not-an-id"])
async def test_a_bad_request_is_refused(running, bad):
    _, http = running
    assert (await http.get(f"/v1/quality/conversations?{bad}")).status_code in (400, 422)
