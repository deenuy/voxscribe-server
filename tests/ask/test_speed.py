"""What code answers or plans without a model, and what a model is not asked twice for."""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest

from app.local.ask import claims, graph, lines, nodes, rules, web
from app.local.ask.live import Answers
from app.local.voice.reminder_store import ReminderStore
from tests.ask.conftest import Script, asked, book_passage, call, document, frames, plan
from tests.ask.test_connected_lists import event, helper, tomorrow  # noqa: F401 - a fixture


@pytest.mark.parametrize("question, tool", [
    ("What does my calendar have for tomorrow?", "read_calendar"), ("How many meetings do I have next week?", "read_calendar"), ("what's on my calendar on Friday", "read_calendar"),
    ("Am I free on Friday?", "read_calendar"), ("Am I free at 3 on Friday?", "read_calendar"), ("What reminders do I have?", "read_reminders"), ("What is in Things today?", "read_things"),
    ("What do I have open in my Apple reminders?", "read_apple_reminders"), ("What did I promise?", "read_promises"), ("What am I waiting for?", "read_promises")])
def test_a_list_is_the_whole_answer(question, tool):
    found = rules.lists(question)
    assert found is not None and (found.call.tool, found.whole) == (tool, True)


@pytest.mark.parametrize("question", ["When is my book due?", "What should I prepare for my meetings tomorrow?", "Which meetings do I have with Sam next week?"])
def test_a_question_about_something_in_a_list_is_not_answered_by_reading_it_out(question):
    found = rules.lists(question)
    assert found is None or not found.whole


@pytest.mark.parametrize("question", ["What is a meeting?", "What do my books say about reminders?", "What did we decide about the calendar app?", "Is there a book on things to do in Oslo?",
                                      "What is on my calendar tomorrow? And what do my notes say about it?"])
def test_other_questions_are_no_list(question):
    assert rules.lists(question) is None or not rules.lists(question).whole


@pytest.mark.parametrize("question, parts", [
    ("What is a data race in C++ and how do I find one?", ["What is a data race in C++", "how do I find one"]), ("Why did the herring leave the bay?", ["Why did the herring leave the bay"]),
    ("What is the pier made of?", ["What is the pier made of"]), ("How do I moor a boat so that it does not hang?", ["How do I moor a boat so that it does not hang"]),
    ("What will the repair cost, where does the money come from, and when does it start?", ["What will the repair cost", "where does the money come from", "when does it start"])])
def test_a_question_that_stands_alone_needs_no_plan(question, parts):
    assert [p for p, _ in rules.parts(question)] == parts


def test_what_points_back_is_looked_for_with_what_it_points_to():
    assert rules.parts("What is a data race in C++ and how do I find one?")[1][1] == "how do I find one (What is a data race in C++)"


@pytest.mark.parametrize("question", ["What did I say about the pier?", "And how old is it?", "What did the board decide last week?", "What is my boat called?", "How is it made?", "What about nails?"])
def test_a_question_that_leans_on_something_is_planned(question):
    assert rules.parts(question) is None


async def test_an_empty_day_is_answered_by_code_and_every_line_is_true(running, helper):  # noqa: F811
    models = Script(None)
    began = time.monotonic()
    result, events = await asked(running[0], "What does my calendar have for tomorrow?", models)
    assert time.monotonic() - began < 2 and models.sees == []
    assert result["answer"] == "There is nothing on your calendar tomorrow [1]." and result["notices"] == []
    assert result["checks"] | {"unsupported": 0, "unsure": 0} == {"answered": True, "claims": 1, "supported": 1, "unsupported": 0, "unsure": 0, "complete": True, "unchecked": 0, "gapsChecked": True, "byCode": True, "rest": None}
    assert [s["name"] for s in result["steps"]] == ["plan", "act", "write", "verify"] and not any(e["type"] == "token" for e in events)


async def test_a_list_is_read_out_whole_and_a_title_marks_nothing_in_it(running, helper):  # noqa: F811
    helper.events = [event("Lunch [9] with **Sam**", tomorrow(12)), event("Dentist", tomorrow(9))]
    result, _ = await asked(running[0], "What do I have tomorrow?", Script(None))
    assert result["answer"].splitlines()[0] == "You have two events on your calendar tomorrow [1]."
    assert result["answer"].index("Dentist") < result["answer"].index("Lunch (9) with Sam") and result["checks"]["claims"] == result["checks"]["supported"] == 3


async def test_a_list_that_cannot_be_read_is_told_as_fast(running):
    models = Script(None)
    result, _ = await asked(running[0], "What do I have on my calendar tomorrow?", models)
    assert result["answer"] == "" and models.sees == [] and "Apple Calendar and Reminders connector is not configured" in result["notices"][0]["text"]


async def test_one_entry_is_found_by_its_name_and_by_no_model(running, helper):  # noqa: F811
    helper.events = [event("Lunch with Sam", tomorrow(12)), event("Dentist, Dr Quist", tomorrow(9) + timedelta(days=20))]
    models = Script(None)
    result, _ = await asked(running[0], "When is my dentist appointment?", models)
    summary, agenda = result["blocks"]
    assert models.sees == [] and summary["text"].startswith("Dentist, Dr Quist is on") and [i["title"] for i in agenda["items"]] == ["Dentist, Dr Quist"]
    result, _ = await asked(running[0], "When is my interview with Fernway?", models)
    assert "found no fernway interview" in result["answer"].lower().replace("interview fernway", "fernway interview") and models.sees == []


async def test_a_question_of_the_world_asks_every_place_at_once_and_no_model_for_a_plan(running, library):
    app, _ = running
    service = library(passages=[book_passage(1, "A data race is two threads that write the same memory at once."), book_passage(2, "To find a data race, run the program with a sanitizer.")])
    await document(app, "Race notes", "The data race in the harbour program was in the counter.")
    models = Script(None, writes=["It is two threads writing at once [1]."])
    result, events = await asked(app, "What is a data race in C++ and how do I find one?", models)
    assert [p for p, _, _ in models.sees][-3:] == ["write", "verify", "suggest"] and "plan" not in [p for p, _, _ in models.sees]
    assert len(service.queries) == 2 and {s["kind"] for s in result["sources"]} == {"book", "document"}
    assert [e["text"] for e in events if e["type"] == "doing"][:2] == ["Looking at what is connected", "Looking through what you keep and searching your books"]


async def test_a_part_whose_words_a_passage_has_needs_no_reflection(running, library):
    library(passages=[book_passage(1, "The herring left the bay because the water became warmer.")])
    models = Script(None, writes=["The water became warmer [1]."])
    await asked(running[0], "Why did the herring leave the bay?", models)
    assert models.saw("reflect") == []
    models = Script(None, writes=["Nothing is said of it [1]."])
    await asked(running[0], "Who built the clock tower of Oslo?", models)
    assert len(models.saw("reflect")) == 1


async def test_places_are_searched_while_a_model_still_plans(running, library):
    app, _ = running
    service = library(passages=[book_passage(1, "Mira kept the light of the harbour.")])
    models = Script(plan(call("search_passages", "Mira harbour light"), simple=True), writes=["She kept the light [1]."])
    real, seen = models.ask, []

    async def slow(purpose, *a, **kw):
        if purpose == "plan":
            await asyncio.sleep(1)
            seen.extend(service.queries)
        return await real(purpose, *a, **kw)
    models.ask = slow
    result, _ = await asked(app, "Did we say who kept the light of the harbour, was it Mira?", models)
    assert len(seen) == 1 and len(service.queries) == 1 and result["sources"]       # and the plan's own words did not search again


async def test_a_part_the_writer_finds_nothing_for_becomes_a_gap(running, library):
    library(passages=[book_passage(1, "The tower is 31 metres high and has many visitors in a year.")])
    models = Script(None, writes=[["It is 31 metres high [1].", "\n\nNOT_F", "OUND: 2"]])
    result, events = await asked(running[0], "How high is the tower and how many visitors does the tower have?", models)
    assert result["answer"] == "It is 31 metres high [1]." and result["gaps"] == ["how many visitors does the tower have"]
    assert "NOT" not in "".join(e["text"] for e in events if e["type"] == "token")


@pytest.mark.parametrize("last, answer, gaps", [
    ("It is 31 metres high [1].\n\nNOT_FOUND: how many visitors the tower has", "It is 31 metres high [1].", ["how many visitors does the tower have"]),
    ("NOT_FOUND: 1, 2", nodes.NOT_FOUND, []), ("**NOT_FOUND:** 1 and 2.", nodes.NOT_FOUND, [])])
async def test_the_word_reaches_nobody_however_the_writer_puts_it(running, library, last, answer, gaps):
    library(passages=[book_passage(1, "The tower is 31 metres high and has many visitors in a year.")])
    result, _ = await asked(running[0], "How high is the tower and how many visitors does the tower have?", Script(None, writes=[last]))
    assert (result["answer"], result["gaps"]) == (answer, gaps)


async def test_a_new_question_ends_the_suggestions_of_the_last(running, library, monkeypatch):
    app, http = running
    library(passages=[book_passage(1, "The herring left the bay because the water became warmer.")])
    ended = asyncio.Event()

    async def forever(_d, _s):
        try:
            await asyncio.sleep(60)
        finally:
            ended.set()
    monkeypatch.setitem(nodes.STEPS, "suggest", forever)
    monkeypatch.setattr(graph, "Models", lambda _app: Script(None, writes=["The water became warmer [1]."]))
    first = asyncio.create_task(http.post("/v1/ask", json={"question": "Why did the herring leave the bay?"}))
    while not any(r.answered for r in Answers.of(app)._runs.values()):
        await asyncio.sleep(0.02)
    second = asyncio.create_task(http.post("/v1/ask", json={"question": "What do I have on my calendar tomorrow?"}))
    await asyncio.wait_for(ended.wait(), 5)
    assert frames((await second).text)[-1]["type"] == "done" and any(e["type"] == "done" for e in frames((await first).text))


async def test_reminders_are_read_out_with_their_day(running):
    app, _ = running
    await ReminderStore.for_pool(app.state.store.pool).add(kind="reminder", text="Wind the clock", fire_at=datetime.now(UTC) + timedelta(hours=3), time_zone="UTC", created_at=datetime.now(UTC))
    models = Script(None)
    result, _ = await asked(app, "What reminders do I have?", models)
    assert result["answer"].startswith("You have one reminder set [1].") and "Wind the clock [1]" in result["answer"] and models.sees == []


def test_the_lines_of_a_model_are_read():
    p = lines.plan("Q: What is the price of the bell?\n- search_passages | bell price | the price; the seller\nsearch_own | bell | the price\nnonsense\nELSEWHERE: Fastmail", "its price?")
    assert (p.question, [c.tool for c in p.calls], p.parts, p.elsewhere) == ("What is the price of the bell?", ["search_passages", "search_own"], ["the price", "the seller"], ["Fastmail"])
    book = lines.plan("read_pages | 14, 3-4 | the rope", "q").calls[0]
    assert (book.document_id, book.start_page, book.end_page) == (14, 3, 4)
    seen = lines.parts_seen("1 yes 2, 5\n**2 no: price of copper nails**\n7 yes 1", [1, 2])
    assert seen[1].passages == [2, 5] and seen[2].search == "price of copper nails" and 7 not in seen
    said = lines.verdicts("1. yes\n2) no: it gives another year\nClaim 3: yes")
    assert [said[n].supported for n in (1, 2, 3)] == [True, False, True] and said[2].reason == "it gives another year"
    assert lines.questions("1. Why was it rung?\nNONE\n- Who rang it?") == ["Why was it rung?", "Who rang it?"]
    for reader in (lambda: lines.plan("I think", "q"), lambda: lines.parts_seen("maybe", [1])):
        with pytest.raises(ValueError):
            reader()


def test_a_question_reads_the_pages_that_fit_best_and_one_page_of_each_site():
    rows = [("Cheap flights", "https://a.example/1", "flights"), ("Career coach role", "https://b.example/x", "career coach after twenty years"),
            ("Career coach guide", "https://b.example/y", "career coach role"), ("120 coach jobs", "https://c.example/list", "")]
    assert [url for _, url, _ in web.fit(rows, "career coach role", 2)] == ["https://b.example/x", "https://a.example/1"]


def test_an_answer_cut_by_its_limit_ends_at_its_last_whole_sentence():
    assert claims.whole_sentences("Short version: It is so [1]. The catch is that the") == "Short version: It is so [1]."


def test_a_site_that_does_not_answer_a_program_comes_last_and_is_better_than_nothing():
    closed = ("Tides, a talk", "https://www.reddit.com/r/tides", "All on tides and the moon.")
    open_ = ("Tides", "https://tides.example/a", "Tides.")
    assert web.fit([closed, open_], "tides and the moon", 3) == [open_, closed] and web.fit([closed], "tides", 3) == [closed]


async def test_a_quick_read_asks_the_browser_only_when_no_page_was_read(monkeypatch):
    asked_for, words = [], {"https://a.example": "words " * 100}

    async def read(url, _seconds=0):
        return words.get(url, "")

    async def by_browser(urls):
        asked_for.append(urls)
        return {}
    monkeypatch.setattr(web, "read", read)
    monkeypatch.setattr(web.searxncrawl, "read", by_browser)
    monkeypatch.setattr(web, "_not_open", lambda _url: False)
    await web.read_all(["https://a.example", "https://b.example"], quick=True)
    assert asked_for == []
    await web.read_all(["https://b.example"], quick=True)
    assert asked_for == [["https://b.example"]]
