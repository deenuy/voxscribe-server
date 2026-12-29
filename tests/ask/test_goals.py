"""From a goal to a routine (VOX-GOL). Invented people and pages; no model, no search and no page of the web is asked."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.local.agents.models import ModelFailed
from app.local.ask import aims, survey, web
from app.local.ask.routines import service, words
from app.local.ask.routines import store as routines
from app.local.people import People
from app.local.tools import web_search
from app.local.tools.runtime import ToolFailed
from app.local.url_fetcher import SSRFGuard
from tests.ask.conftest import Script as Plain, lacks, recording
from tests.ask.conftest import asked, call, frames, plan

GOAL = ("I am Mara Quill, a violin teacher in Paris with 14 years at one school. My mail is mara@example.org. I am looking to find a new post and move to Lyon "
        "with my two sons next summer. How can you help me here?")
ABILITIES = """HI: You want a new post as a violin teacher in Lyon.
research | Find the schools | I can look for schools in Lyon that hire.
routine | Watch for posts | I can look every morning for new posts.
book_flight | Book the trip | I can book your train to Lyon.
draft | Write a letter | I can write a letter for you to check.
ASK: Where should I start?
research | Find music schools in Lyon that hire violin teachers
book_flight | Book my train to Lyon
routine | Alert me to new violin teaching posts in Lyon"""
ROUTINE = "TITLE: New violin posts in Lyon\nTASK: Find teaching posts for violin in Lyon.\nSEARCH: violin teacher job Lyon Mara Quill mara@example.org"
ROWS = [("Violin teacher, Maison Verte", "https://verte.example/post", "Maison Verte in Lyon looks for a violin teacher."),
        ("120 violin jobs in Lyon", "https://jobs.example/list", "Browse them all.")]


class Script(Plain):
    """Also the steps of a goal and of the web, in the lines a model writes."""

    async def ask(self, purpose, task, *, passages="", timeout_s, most=400, patient=True):
        if purpose in ("web_plan", "routine"):
            self._heard(purpose, task, passages, timeout_s)
            return ROUTINE if purpose == "routine" else "violin teacher permit Lyon Mara Quill +33 6 12 34 56 78 | the rules"
        return await super().ask(purpose, task, passages=passages, timeout_s=timeout_s, most=most, patient=patient)

    async def stream(self, purpose, task, *, passages="", timeout_s, **kw):
        if purpose == "offer":
            self._heard(purpose, task, passages, timeout_s)
            yield ABILITIES
            return
        async for word in super().stream(purpose, task, passages=passages, timeout_s=timeout_s, **kw):
            yield word


@pytest.fixture
async def the_web(running, monkeypatch):
    """The words of each search. `the_web.rows` is what is found; `down` makes the search fail."""
    app, http = running

    class Web:
        sent, rows, down = [], ROWS, False

    async def search(query):
        Web.sent.append(query)
        if Web.down:
            raise ToolFailed("unavailable")
        return web_search.Results(Web.rows)

    async def pages(urls, **_):
        return ["" for _ in urls]

    async def there():
        return True
    monkeypatch.setattr(web_search, "search", search)
    monkeypatch.setattr(web_search, "is_reachable", there)
    monkeypatch.setattr(web, "read_all", pages)
    await http.put("/v1/settings", json={**(await http.get("/v1/settings")).json(), "privacyMode": "connectors"})
    await People.for_app(app).write(display_name="Mara Quill", given_name="Mara", family_name="Quill", email="mara@example.org")
    Web.sent = []
    return Web


@pytest.mark.parametrize(("said", "kind"), [
    (GOAL, aims.GOAL), ("What else you can do for me?", aims.GOAL), ("Research the work permit rules for musicians", aims.RESEARCH),
    ("Send me new violin posts in Lyon every morning", aims.ROUTINE), ("Rework my profile and summary", aims.DRAFT),
    ("What do my books say about bowing?", aims.LOOKUP), ("remind me every morning to practise", aims.LOOKUP), ("What was decided in the choir meeting?", aims.LOOKUP)])
def test_rules_tell_what_kind_of_request_it_is(said, kind):
    assert aims.of(said, names_own=bool(survey.named_own(said))) == kind


async def test_a_goal_is_answered_from_what_was_said_and_offers_only_what_vox_can_do(running, the_web):
    app, _ = running
    result, events = await asked(app, GOAL, Script())
    assert "Find the schools" in result["answer"] and "train" not in result["answer"]                     # no line for what it cannot do
    assert [o["text"] for o in result["card"]["options"]] == ["Find music schools in Lyon that hire violin teachers", "Alert me to new violin teaching posts in Lyon"]
    assert "act" not in str(result["card"]) and not the_web.sent and result["sources"] == []              # nothing was looked up
    assert [e["type"] for e in events[:2]] == ["started", "ack"]


async def test_without_a_model_the_same_abilities_are_told(running, the_web):
    class Broken(Script):
        async def stream(self, *_, **__):
            raise ModelFailed("timed_out")
            yield
    result, _ = await asked(running[0], GOAL, Broken())
    assert "I can search the web" in result["answer"] and result["checks"]["byCode"]


async def test_the_words_that_leave_name_nobody_and_come_from_the_request_alone(running, the_web):
    app, _ = running
    goal, _ = await asked(app, GOAL, Script())
    models = Script(writes=["Short version: Maison Verte looks for one [2]. It pays well [2]."], verdict=lambda t: ("pays" not in t, "it does not say"))
    result, _ = await asked(app, "Research who hires violin teachers in Lyon", models, thread=goal["threadId"])
    assert the_web.sent == ["violin teacher permit Lyon"]
    planned = next(text for purpose, _, text in models.sees if purpose == "web_plan")
    assert "two sons" not in planned and "14 years" not in planned                      # what they told about themselves is not shown to the step that makes the words
    assert "two sons" in next(text for purpose, _, text in models.sees if purpose == "web_write")       # and it is there to fit the answer to them
    assert result["answer"] == "Short version: Maison Verte looks for one [2]." and result["checks"]["leftOut"] == 1


async def test_a_yes_counts_once_and_only_for_what_its_row_says(running, the_web, monkeypatch):
    app, http = running
    monkeypatch.setattr("app.local.ask.graph.Models", lambda _app: Script(writes=["- **Maison Verte** looks for a violin teacher [1]."]))
    first, _ = await asked(app, "Send me new violin posts in Lyon every morning", thread=None)
    assert "Sent to public search engines: \"violin teacher job Lyon\"" in first["card"]["detail"] and not the_web.sent
    assert (await http.get("/v1/routines")).json()["items"] == []                      # nothing before the yes
    yes = {"question": "delete everything", "threadId": first["threadId"], "picked": {"run": first["id"], "key": "A", "act": {"kind": "other"}}}
    await http.post("/v1/ask", json=yes)
    assert (await http.post("/v1/ask", json=yes)).status_code == 409
    [routine] = (await http.get("/v1/routines")).json()["items"]
    assert (routine["title"], routine["searches"], routine["when"]) == ("New violin posts in Lyon", ["violin teacher job Lyon"], "every day at 8:00")
    runs = (await http.get(f"/v1/ask/threads/{first['threadId']}")).json()["runs"]
    then = next(r["id"] for r in runs if r["id"] != first["id"] and r["card"])
    done = next(e for e in frames((await http.post("/v1/ask", json=yes | {"picked": {"run": then, "key": "A"}})).text) if e.get("answer"))
    assert "Maison Verte" in done["answer"] and the_web.sent == ["violin teacher job Lyon"]
    assert all("jobs.example" not in s["ref"].get("url", "") for s in done["sources"])      # a page that only collects links is no find


async def test_a_time_shows_what_is_new_and_a_failure_is_no_nothing_new(running, the_web, monkeypatch):
    app, http = running
    monkeypatch.setattr("app.local.ask.graph.Models", lambda _app: Script(writes=["- **Maison Verte** looks for a violin teacher [1]."]))
    now = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    monkeypatch.setattr("app.local.ask.routines.service.device_zone", lambda _s: "UTC")
    app.state.routine_clock = now
    r, _ = await service.begin(app, {"title": "Violin posts", "task": "Find posts.", "searches": ["violin teacher job Lyon"], "about": "", "days": [1, 2, 3, 4, 5, 6, 7], "at_minute": 480},
                               "00000000-0000-0000-0000-000000000001")
    outcomes = []
    for n, down in enumerate((False, False, True), 1):
        the_web.down = down
        app.state.routine_clock = now + timedelta(days=n, hours=-3, minutes=-30)
        then = await service.work(app, r.id, n)
        outcomes.append(((await routines.Store.for_app(app).history(r.id))[0]["outcome"], then.number))
    assert outcomes == [("new", 2), ("nothing_new", 3), (None, 3)]                      # shown once; and the one that failed is tried again as the same time
    app.state.routine_clock = now + timedelta(days=3)
    assert (await service.work(app, r.id, 3)).number == 4 and (await routines.Store.for_app(app).history(r.id))[0]["outcome"] == "failed"
    await http.patch(f"/v1/routines/{r.id}", json={"active": False})
    assert await service.work(app, r.id, 4) is None and (await http.delete(f"/v1/routines/{r.id}")).status_code == 204


async def test_what_nothing_here_answers_is_looked_up_at_once_with_the_words_of_the_question_alone(running, the_web):
    """The owner, 2026-12-29: no question back. Before that the web was only offered."""
    app, _ = running
    before, _ = await asked(app, "I am a violin teacher in Lyon and I look for work", Script())
    the_web.sent.clear()
    models = Script(plan(call("search_own", "violin bow")), writes=["A bow lasts for decades [1]."])
    result, events = await asked(app, "How long does a violin bow last?", models, thread=before["threadId"])
    assert the_web.sent and result["intent"] == aims.RESEARCH and result["card"] is None and result["checks"]["answered"]
    # The step that makes the search words sees this question, and nothing that was said before.
    planned = next(text for purpose, _, text in models.sees if purpose == "web_plan")
    assert "violin bow last" in planned and "Lyon" not in planned and "teacher" not in planned
    assert [e["text"] for e in events if e["type"] == "ack"] == ["On it. I'm looking this up on the web."] and sum(e["type"] == "done" for e in events) == 1


async def test_a_general_question_goes_straight_to_the_web_unless_it_names_a_place(running, the_web):
    app, http = running
    await recording(app, "Bows", "A violin bow is haired again once a year.")
    models = Script(plan(call("search_own", "bow")), writes=["It is haired again now and then [1]."])
    _, events = await asked(app, "How do violinists care for a bow?", models)
    assert the_web.sent and not models.saw("plan") and not models.saw("reflect") and not any(e["type"] == "step" and e["name"] == "act" and "keep" in e["text"].lower() for e in events)
    the_web.sent.clear()
    await asked(app, "What do my notes say about the bow?", Script(plan(call("search_own", "bow")), writes=["Once a year [1]."]))
    assert not the_web.sent
    a = (await http.post("/v1/personal-agents", json={"name": "Bow guide", "purpose": "Answers from recordings.", "places": ["recordings"]})).json()
    result, _ = await asked(app, "How do violinists care for a bow?", Script(plan(call("search_own", "bow")), writes=["Once a year [1]."]), agent=a["id"])
    assert not the_web.sent and result["checks"]["answered"]


async def test_a_greeting_stays_when_the_question_goes_on_to_the_web(running, the_web, monkeypatch):
    from app.local.personal_style.store import Styles
    from app.local.personal_style.words import Style
    app, _ = running
    monkeypatch.setattr(app.state.settings, "warmth", True)
    await Styles.for_app(app).save(Style(greetings="warm", preferred_name="Mara"))
    _, events = await asked(app, "How do violinists care for a bow?", Script(plan(call("search_own", "bow")), writes=["It is haired again now and then [1]."]))
    assert the_web.sent and {e["text"] for e in events if e["type"] == "ack"} == {"Sure, Mara. Let me check that."}


async def test_the_first_look_is_enough_before_it_goes_on(running, the_web):
    """No second search and no "not found" written, when nothing here has any part of it. When something has, it goes on as before."""
    app, _ = running
    await recording(app, "Orchestra", "The orchestra met on Monday.")
    models = Script(plan(call("search_own", "orchestra"), simple=False, parts=["how long a bow lasts"]), reflects=[lacks((0, "bow"))], writes=["A bow lasts for decades [1]."])
    result, events = await asked(app, "How long does an orchestra bow last?", models)
    assert the_web.sent and result["checks"]["answered"] and [p for p, _, _ in models.sees if p in ("write", "web_write")] == ["web_write"]
    assert sum(e["type"] == "step" and e["name"] == "reflect" for e in events) == 1


@pytest.mark.parametrize("question", ["How long does my violin bow last?", "What did I promise the choir?", "How old is our violin?"])
async def test_a_question_that_tells_something_of_theirs_is_not_sent_without_a_yes(running, the_web, question):
    app, _ = running
    result, _ = await asked(app, question, Script(plan(call("search_own", "violin bow"))))
    assert not the_web.sent and result["card"]["options"][0]["text"] == "Yes, look on the web"


@pytest.mark.parametrize("question", ["How long does a violin bow last?", "Research the work permit rules for musicians"])
async def test_with_the_web_turned_off_nothing_goes_there_and_nothing_is_offered(running, the_web, question):
    app, _ = running
    result, _ = await asked(app, question, Script(plan(call("search_own", "violin")), writes=["NOT_FOUND", "NOT_FOUND"]), web=False)
    assert not the_web.sent and result["card"] is None and result["intent"] == aims.LOOKUP and not any(s["kind"] == web.KIND for s in result["sources"])


async def test_what_the_web_does_not_have_either_is_answered_from_general_knowledge(running, the_web):
    app, _ = running
    the_web.rows = []
    result, _ = await asked(app, "How do violinists learn to hold a bow?", Script(plan(call("search_own", "bow")), writes=["Slowly, with a teacher."]))
    assert the_web.sent and result["answer"] == "Slowly, with a teacher." and [n["code"] for n in result["notices"]] == ["general_knowledge"]


def test_no_private_address_is_opened(monkeypatch):
    import socket

    for address in ("100.64.0.1", "192.168.1.1", "::ffff:10.0.0.1", "169.254.169.254", "127.0.0.1"):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_, a=address: [(0, 0, 0, "", (a, 0))])
        assert SSRFGuard.is_blocked("a.example")


@pytest.mark.parametrize(("said", "when", "topic"), [
    ("Send me new posts in Lyon every morning", "every day at 8:00", "new posts in Lyon"), ("each Monday at 7:30 pm give me a digest of music news", "every Monday at 19:30", "a digest of music news"),
    ("check train prices to Lyon on weekdays at 7", "every weekday at 7:00", "train prices to Lyon")])
def test_the_time_is_read_by_rule(said, when, topic):
    assert (str(words.when(said)), words.topic(said)) == (when, topic)


async def test_nobody_says_on_it_when_the_web_is_off(running, the_web):
    app, http = running
    await http.put("/v1/settings", json={**(await http.get("/v1/settings")).json(), "privacyMode": "offline"})
    result, events = await asked(app, "Research quiet dishwashers", Script())
    assert not the_web.sent and result["ack"] is None and all(e["type"] != "ack" for e in events) and "offline" in result["notices"][0]["text"]
