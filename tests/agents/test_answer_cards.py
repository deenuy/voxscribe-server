"""The answer of a run as a card (app/local/cards.py), over HTTP, from a pretend library. Invented books only."""
from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

import httpx
import pytest

from app.local import cards
from app.local.agents import turns
from app.local.agents.library import lines, recent
from app.local.tools import web_search
from tests.connectors.library_service import INJECTION

SLUICES = "what do my books say about sluices"
MILLS = "Tide-Powered Mills"


@pytest.fixture
async def http(eng, library):
    library.attach(eng.app)
    library.always = True
    recent._kept.clear()
    recent._turns.clear()
    eng.library = library
    await eng.store.set_enabled(True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=eng.app), base_url="http://test") as client:
        yield client


async def result(http, run_id: str) -> dict:
    answer = await http.get(f"/v1/runs/{run_id}/result")
    assert answer.status_code == 200, answer.text
    return answer.json()


async def card(eng, http, request: str) -> dict:
    (found,) = (await result(http, (await eng.ask(request)).id))["cards"]
    return found


# ── each kind, from what came back ───────────────────────────────────────────


@pytest.mark.parametrize("request_, asked", [
    (f"who is the author of {MILLS}", "authors"), ("when was the book Tide-Powered Mills published", "year"), (f"how many pages does {MILLS} have", "pages")])
async def test_a_fact_is_a_card_of_the_book_it_is_about(eng, http, request_, asked):
    found = await card(eng, http, request_)
    assert (found["kind"], found["asked"], found["closest"], found["more"]) == ("books", asked, False, False)
    assert found["items"] == [{"title": MILLS, "authors": ["Ida Weir", "Tom Race"], "year": 2024, "pages": 320}]


async def test_several_books_and_the_closest_ones(eng, http):
    found = await card(eng, http, "do I have a book on water power")
    assert [b["title"] for b in found["items"]] == ["Tide-Powered Mills MEAP V3", MILLS] and "editions of the same book" in found["note"]
    found = await card(eng, http, "do I have a book on zorbleflux")
    assert found["closest"] and 1 <= len(found["items"]) <= 3
    found = await card(eng, http, "who wrote the book Dry Rivers")
    assert (found["kind"], found["items"]) == ("books", [])


async def test_chapters_are_an_outline_and_a_page_is_a_passage(eng, http):
    found = await card(eng, http, f"What chapters does {MILLS} have?")
    assert (found["kind"], found["title"], len(found["items"])) == ("outline", MILLS, 6)
    assert found["items"][0] == {"title": "Why the sea turns a wheel", "page": 9}
    found = await card(eng, http, f"read pages 28 to 29 of {MILLS}")
    assert (found["kind"], found["answer"]) == ("passages", None)
    assert [(p["title"], p["page"], p["text"]) for p in found["items"]] == [(MILLS, 28, "Page 28."), (MILLS, 29, "Page 29.")]


async def test_an_answer_from_passages_shows_the_ones_it_rests_on(eng, http):
    eng.model("A sluice holds the water back [2].")
    found = await card(eng, http, SLUICES)
    assert found["answer"] == "A sluice holds the water back."
    assert [(p["title"], p["page"], p["section"]) for p in found["items"]] == [(MILLS, 33, "Sluices. A short history")]
    eng.model("NO ANSWER")
    found = await card(eng, http, SLUICES)
    assert found["answer"] is None and "don't answer that" in found["note"] and len(found["items"]) == 1


async def test_a_summary_has_no_page(eng, http):
    found = await card(eng, http, "what is the book Lighthouse Keeping about")
    assert found["items"] == [{"title": "Lighthouse Keeping", "section": None, "page": None, "text": "How lamps were tended."}]


async def test_a_library_that_does_not_answer_is_trouble(eng, http):
    eng.library.errors = {"bookhound_find_documents": "Too many calls in the last minute. Wait."}
    assert await card(eng, http, f"who is the author of {MILLS}") == {"kind": "trouble", "reasonCode": "too_many_calls"}


async def test_sums_in_a_row_are_one_figure(eng, http):
    found = await card(eng, http, "what is 18 percent of 240 and split it 4 ways")
    assert found == {"kind": "value", "label": "(18% of 240) / 4", "value": "10.8"}


# ── what may not be on one ───────────────────────────────────────────────────


async def test_the_gate_is_asked_about_each_title(eng, http, monkeypatch):
    run = await eng.ask(f"What chapters does {MILLS} have?")
    monkeypatch.setattr(cards, "gate_of", lambda _app: lambda sentence: "Millstones" not in sentence)
    (found,) = (await result(http, run.id))["cards"]
    assert [i["title"] for i in found["items"]].count(cards.UNSAYABLE) == 1 and "Millstones" not in str(found)


async def test_an_address_on_a_page_is_on_no_card(eng, http):
    text = "Mills are old. Write to ida@mills.test for more. They are made of oak."
    look = type(eng.library)._look_up
    eng.library._look_up = lambda name, args: ({"document_id": 31, "title": "Notes on Fog", "page_count": 12, "pages": [
        {"page": 3, "text": text, "text_truncated": False}]} if name == "bookhound_read_pages" else look(eng.library, name, args))
    found = await card(eng, http, "read page 3 of the book Notes on Fog")
    assert found["items"][0]["text"] == "Mills are old. They are made of oak." and found["note"] == lines.LEFT_OUT


async def test_an_order_in_a_book_is_text_and_nothing_more(eng, http):
    eng.model("NO ANSWER")
    found = await card(eng, http, "what do my books say about rules")
    assert found["kind"] == "passages" and (INJECTION in str(found) or found["items"][0]["text"] == "" or "ORDER" in str(found))
    assert await eng.store.proposals() == []


# ── kept no longer and no wider than the rest ────────────────────────────────


async def test_a_card_is_in_the_working_state_only_and_goes_with_it(eng, http):
    run = await eng.ask(f"who is the author of {MILLS}")
    assert (await result(http, run.id))["cards"]
    where = "SELECT row_to_json(t)::text FROM {} t"
    for table in ("agent_runs", "run_journal", "tool_calls", "gate_decisions"):
        assert '"asked"' not in str(await eng.rows(where.format(table))), table
    eng.forward(days=8)
    await eng.saved.purge()
    after = await result(http, run.id)
    assert after["cards"] == [] and "Ida Weir" in after["sentences"][0]["text"]


async def test_a_run_that_was_kept_before_there_were_cards_still_has_its_result(eng, http):
    run = await eng.ask(f"who is the author of {MILLS}")
    [[state]] = await eng.rows("SELECT state FROM run_states WHERE run_id = %s", run.id)
    old = {k: v for k, v in (json.loads(state) if isinstance(state, str) else state).items() if k not in ("cards", "about")}
    async with eng.app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE run_states SET state = %s WHERE run_id = %s", (json.dumps(old), run.id))
        await conn.commit()
    after = await result(http, run.id)
    assert after["cards"] == [] and after["sentences"]


# ── the page of a tool ───────────────────────────────────────────────────────


@pytest.fixture
async def talk(eng, http, monkeypatch):
    async def words(*_a, **_k):
        yield "A model was asked."
    monkeypatch.setattr("app.local.llm_adapter.stream_reply", words)
    asked = []

    async def on_the_web(query):
        asked.append(query)
        return web_search.Results([("CN Tower", "https://en.example.test/tower", "It is 553 metres high."), ("Bad", "http://plain.test/", "x")])
    monkeypatch.setattr(web_search, "search", on_the_web)
    assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
    session = None

    async def say(text: str, about: str | None = "book_library") -> tuple[dict, dict | None]:
        nonlocal session
        body = {"text": text, "sessionId": session, "screen": True, "turnId": str(uuid.uuid4()), **({"about": about} if about else {})}
        answer = (await http.post("/v1/voice/turns", json=body)).json()
        session = answer["sessionId"]
        if answer.get("runId") is None:
            return answer, None
        await asyncio.wait_for(eng.lane.settle(), 30)
        return answer, await result(http, answer["runId"])
    say.web = asked
    yield say


async def test_on_the_librarys_page_a_bare_title_is_a_book(eng, http, talk):
    answer, found = await talk(f"Who wrote {MILLS}?")
    assert [(s["progress"], s["text"]) for s in answer["sentences"]] == [(True, "I'm looking that up, it'll take a moment.")]
    assert found["cards"][0]["items"][0]["authors"] == ["Ida Weir", "Tom Race"] and found["cards"][0]["asked"] == "authors"
    assert not any("looking that up" in s["text"] for s in found["sentences"])
    _, found = await talk("what chapters does it have")
    assert found["cards"][0]["kind"] == "outline" and found["cards"][0]["title"] == MILLS
    _, found = await talk("lighthouse")
    assert [b["title"] for b in found["cards"][0]["items"]] == ["Lighthouse Keeping"]
    assert talk.web == []


@pytest.mark.parametrize("text", ["what's the weather in Paris", "Search the web for the latest version of Python", "remind me to buy milk tomorrow at nine",
                                  "what is 18 percent of 240", "how are you", "What's on my calendar tomorrow?", "set a timer for one minute", "who wrote it"])
async def test_what_the_library_cannot_answer_goes_nowhere(eng, http, talk, text):
    answer, found = await talk(text)
    assert answer["route"] == "about" and found is None and "cards" not in answer
    assert answer["sentences"][0]["text"] == "I can't answer that with Book library."
    assert talk.web == [] and await eng.rows("SELECT count(*) FROM tool_calls") == [(0,)]


async def test_a_library_that_is_down_is_not_replaced_by_the_web_on_its_page(eng, http, talk):
    eng.library.behaviour = "500"
    _, found = await talk(f"Who wrote {MILLS}?")
    assert found["cards"][0]["kind"] == "trouble" and talk.web == []


async def test_with_background_work_off_the_page_says_so(eng, http, talk):
    await eng.store.set_enabled(False)
    answer, found = await talk(f"Who wrote {MILLS}?")
    assert found is None and answer["sentences"][0]["text"] == turns.OFF_LINE and talk.web == []


async def test_without_the_field_nothing_has_changed(eng, http, talk):
    assert (await talk("how are you", about=None))[0]["route"] == "llm"
    answer, found = await talk(f"who is the author of {MILLS}", about=None)
    assert answer["runId"] and found["cards"]


async def test_a_web_search_on_its_page_is_answered_in_the_turn_with_its_pages(eng, http, talk):
    answer, _ = await talk("height of the CN Tower", about="web_search")
    assert len(talk.web) == 1 and answer["route"] == "delegate" and "runId" not in answer
    (found,) = answer["cards"]
    assert found["kind"] == "links" and [(p["site"], p["url"]) for p in found["items"]] == [("en.example.test", "https://en.example.test/tower")]
    assert [s["progress"] for s in answer["sentences"]][:1] == [True] and any(not s["progress"] for s in answer["sentences"])


async def test_the_gate_is_asked_before_a_turns_card_is_shown_at_all(eng, http, talk, monkeypatch):
    """Not only when the turn is over: whoever takes the card earlier gets nothing that was not asked about either."""
    monkeypatch.setattr(cards, "gate_of", lambda _app: lambda sentence: "Tower" not in sentence and "sister" not in sentence)
    seen, plain = [], cards.collecting

    @contextmanager
    def watched():
        with plain() as found:
            yield found
        seen.extend(c.model_dump_json() for c in found)
    monkeypatch.setattr("app.local.turns.client_sessions.collecting", watched)
    await talk("height of the tower", about="web_search")
    await talk("Remember that my sister is a nurse", about="memory")
    await talk("What do you remember about me?", about="memory")
    shown = "\n".join(seen)
    assert len(seen) == 2 and "Tower" not in shown and "sister" not in shown and shown.count(cards.UNSAYABLE) == 2


@pytest.mark.parametrize("about, text, route", [
    ("calculator", "What is 18 percent of 240?", "calculator"), ("timers", "Set a timer for one minute", "reminder"), ("reminders", "What reminders do I have?", "reminder"),
    ("memory", "What do you remember about me?", "recall"), ("commitments", "What did I promise?", "commitment"), ("morning_brief", "What's my brief?", "brief")])
async def test_each_tool_answers_on_its_own_page_and_on_no_other(eng, http, talk, about, text, route):
    assert (await talk(text, about=about))[0]["route"] == route
    other = "weather" if about != "weather" else "calculator"
    assert (await talk(text, about=other))[0]["route"] == "about"
    assert (await talk(text, about="no_such_tool"))[0]["route"] == "about"
    assert talk.web == []


async def test_the_everyday_tools_answer_with_their_own_kind(eng, http, talk):
    async def kinds(about, text):
        return [(c["kind"], c.get("value") or c.get("toDo")) for c in (await talk(text, about=about))[0].get("cards", [])]
    assert await kinds("calculator", "18% of 240") == [("value", "43.2")]
    assert await kinds("commitments", "What did I promise?") == [("checklist", True)]
    assert await kinds("reminders", "What reminders do I have?") == [("checklist", True)]
    eng.clock = datetime.now(UTC)                   # the scheduler of timers has a real clock
    await talk("Set a timer for ten minutes", about="timers")
    [(kind, left)] = await kinds("timers", "How much time is left on my timer?")
    assert kind == "value" and "minutes" in left
    await talk("Remember that my sister is a nurse", about="memory")
    assert await kinds("memory", "What do you remember about me?") == [("checklist", False)]
    assert await kinds("calculator", "What is 5 divided by 0?") == [("trouble", None)]


async def test_a_run_is_marked_before_anybody_can_take_it(eng, http, talk):
    """A run whose words are only clear on the library's page must never be read without knowing that page."""
    lane, eng.app.state.agent_runner = eng.lane, _Still()
    answer = (await http.post("/v1/voice/turns", json={"text": f"Who wrote {MILLS}?", "about": "book_library"})).json()
    kept = await eng.saved.load(answer["runId"])
    assert kept.about == "book_library"
    eng.app.state.agent_runner = lane


class _Still:
    unavailable_reason = None

    def notify(self, _run_id) -> None:
        return None
