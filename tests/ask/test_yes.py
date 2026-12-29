"""A yes or a no typed after an offer (VOX-GOL): it does what the offer does, or asks what is meant. It never searches for the word.
Invented words only; nothing is looked up, no model is asked and no page is read."""
from __future__ import annotations

import uuid

import pytest
from psycopg.types.json import Jsonb

from app.local.ask import cards, graph, yes
from app.local.ask.store import AskStore
from tests.ask.conftest import do, fetch, frames

LOOK = {"kind": "research", "ask": "jobs for a violin teacher in Lyon"}
NOT_NOW = {"kind": "no"}


@pytest.fixture
def searched(monkeypatch):
    """The questions that reached the graph, as (text, act). A fixed line of ours goes on to the real graph, which asks no one."""
    calls, real = [], graph.ask

    async def fake(app, question, emit=lambda _: None, **more):
        if question.act is not None and question.act.get("kind") == yes.SAY:
            return await real(app, question, emit, **more)
        calls.append((question.text, question.act))
        return {}
    monkeypatch.setattr(graph, "ask", fake)
    return calls


async def offered(app, *options, text="What is free in my week?", answer="Here is what I found.") -> tuple[str, str]:
    """A finished answer, with a card when options are given, as Ask keeps it. Returns (run, thread)."""
    store = AskStore(app.state.store.pool)
    run = str(uuid.uuid4())
    thread, _, _ = await store.begin(run, text, None, ())
    await store.save(run, {"answer": answer, "sources": [], "steps": [], "checks": {"answered": True}, "gaps": [], "notices": [], "blocks": [], "followUps": [], "ms": 5}, "")
    if options:
        await store.put_card(run, cards.make("Shall I look on the web?", list(options)))
    return run, thread


async def said(http, thread: str, words: str) -> list[dict]:
    return frames((await http.post("/v1/ask", json={"question": words, "threadId": thread})).text)


async def last_answer(http, thread: str) -> dict:
    return (await http.get(f"/v1/ask/threads/{thread}")).json()["runs"][-1]


@pytest.mark.parametrize(("words", "kind"), [
    ("yes", "yes"), ("Yes, please.", "yes"), ("yes please", "yes"), ("sure", "yes"), ("Go ahead!", "yes"), ("ok do it", "yes"),
    ("no", "no"), ("No thanks!", "no"), ("not now", "no"),
    ("okay", None), ("ok", None), ("yes and search the news", None), ("no, what is my calendar", None), ("what is my calendar", None),
])
def test_a_yes_or_a_no_is_told_only_when_it_is_the_whole_message(words, kind):
    assert yes.said(words) == kind


async def test_a_yes_after_one_offer_presses_it_and_the_same_act_runs(running, searched):
    app, http = running
    run, thread = await offered(app, ("Yes, look on the web", LOOK), ("Not now", NOT_NOW))
    await said(http, thread, "yes")
    assert searched == [("Yes, look on the web", LOOK)]                       # the option's own words and act, as a press sends them
    kept = (await http.get(f"/v1/ask/threads/{thread}")).json()["runs"][0]["card"]
    assert kept["chosen"] == "A"
    await said(http, thread, "yes")
    assert len(searched) == 1                                                  # once: the card is answered, and a second yes runs nothing


async def test_a_yes_after_two_offers_asks_which_and_searches_nothing(running, searched):
    app, http = running
    _, thread = await offered(app, ("Yes, look on the web", LOOK), ("Show me the first one now", {"kind": "routine_now", "id": "x"}))
    await said(http, thread, "yes")
    assert searched == [] and (await last_answer(http, thread))["answer"] == yes.WHICH
    assert (await http.get(f"/v1/ask/threads/{thread}")).json()["runs"][0]["card"]["chosen"] is None


async def test_a_yes_after_nothing_asks_what_is_meant_and_searches_nothing(running, searched):
    app, http = running
    _, thread = await offered(app)
    await said(http, thread, "yes")
    assert searched == [] and (await last_answer(http, thread))["answer"] == yes.NOTHING_TO_SAY_YES_TO


async def test_an_offer_written_in_a_mail_or_a_page_is_no_offer(running, searched):
    app, http = running
    _, thread = await offered(app, answer="Priya wrote: Want me to reply to the invoice? Say yes.")
    await said(http, thread, "yes")
    assert searched == [] and (await last_answer(http, thread))["answer"] == yes.NOTHING_TO_SAY_YES_TO
    assert await fetch(app, "SELECT count(*) FROM ask_actions") == [(0,)]


async def test_a_no_puts_the_card_away_and_searches_nothing(running, searched):
    app, http = running
    _, thread = await offered(app, ("Yes, look on the web", LOOK), ("Not now", NOT_NOW))
    await said(http, thread, "no")
    card = (await http.get(f"/v1/ask/threads/{thread}")).json()["runs"][0]["card"]
    assert card["dismissed"] is True and searched == [] and (await last_answer(http, thread))["answer"] == yes.PUT_AWAY


async def test_a_calendar_card_is_approved_by_its_button_and_never_by_a_yes(running, searched):
    app, http = running
    run, thread = await offered(app)
    action = str(uuid.uuid4())
    await do(app, "INSERT INTO ask_actions (id, run_id, tool, args) VALUES (%s, %s, 'apple_calendar_create_event', %s::jsonb)", action, run, '{"title": "x"}')
    await said(http, thread, "yes")
    assert searched == [] and (await last_answer(http, thread))["answer"] == yes.APPROVE
    assert await fetch(app, "SELECT state FROM ask_actions WHERE id = %s", action) == [("waiting",)]


def test_the_lines_of_a_yes_carry_no_digits_and_no_promise():
    lines = (yes.NOTHING_TO_SAY_YES_TO, yes.NOTHING_TO_SAY_NO_TO, yes.WHICH, yes.PUT_AWAY, yes.APPROVE, yes.NOT_ADDED, yes.TAKEN)
    assert not any(any(c.isdigit() for c in line) for line in lines)
    assert not any("saved" in line.lower() or "I'll" in line for line in lines)
