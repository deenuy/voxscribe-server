"""The quick ways of Ask in a session: a list read by code, a plan made by code, a search begun before the plan, one text of
passages for every step. Each has to respect the project, and none may cost a question outside a project anything."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.local.ask import graph, nodes
from app.local.ask.project import Project
from app.local.ask.state import PartSeen
from app.local.voice.reminder_store import ReminderStore
from tests.ask.conftest import (
    Script,
    asked,
    book_passage,
    call,
    document,
    fetch,
    frames,
    plan,
)
from tests.ask.conftest import library as library
from tests.projects.conftest import note, project, put_in, remembered

ALONE = "What does a red lantern cost?"                  # code plans this one
LEANS = "Did we say what our lantern costs?"             # and a model this one
LIST = "What reminders do I have?"


async def remind(app, text: str = "Wind the lantern clock") -> None:
    await ReminderStore.for_pool(app.state.store.pool).add(kind="reminder", text=text, fire_at=datetime.now(UTC) + timedelta(hours=3), time_zone="UTC", created_at=datetime.now(UTC))


async def quotes(app, http) -> str:
    """A project with one quote, another project with another one, and one that is in none."""
    key, other = await project(http), await project(http, "Other")
    await put_in(app, key, await document(app, "Quote", "Each red lantern costs four euros."))
    await put_in(app, other, await document(app, "Their quote", "Each red lantern costs nine euros."))
    await document(app, "Old quote", "Each red lantern costs seven euros.")
    return key


def looks(result) -> list[str]:
    return [s["tool"] for s in result["steps"] if s["name"] == "act"]


def titles(result) -> list[str]:
    return [s["title"] for s in result["sources"]]


# ── a plan made by code ──────────────────────────────────────────────────────


async def test_code_plans_the_project_first(running, library):
    app, http = running
    library(passages=[book_passage(1, "A red lantern cost nine shillings then.", title="Old prices")])
    key = await quotes(app, http)
    models = Script(None)
    result, _ = await asked(app, ALONE, models, project=key)
    assert models.saw("plan") == [] and [t for t in looks(result) if t != "recall_project_memory"][0] == "search_project"
    assert titles(result)[0] == "Quote" and {"Old quote", "Old prices"} <= set(titles(result))


async def test_code_plans_nothing_but_the_project_when_it_is_held_to_it(running, library):
    app, http = running
    service = library(passages=[book_passage(1, "A red lantern cost nine shillings then.")])
    models = Script(None)
    result, _ = await asked(app, ALONE, models, project=await quotes(app, http), sources=("project",))
    assert titles(result) == ["Quote"] and service.calls() == [] and models.saw("plan") == []
    assert set(looks(result)) <= {"search_project", "recall_project_memory"}


async def test_each_part_that_code_finds_is_looked_for_in_the_project(running):
    app, http = running
    key = await quotes(app, http)
    await put_in(app, key, await document(app, "Rules", "The market hall closes at ten."))
    result, _ = await asked(app, "What does a red lantern cost and when does the market hall close?", Script(None), project=key, sources=("project",))
    assert set(titles(result)) == {"Quote", "Rules"} and looks(result).count("search_project") == 2


async def test_outside_a_project_code_plans_as_before(running):
    app, http = running
    await quotes(app, http)
    result, _ = await asked(app, ALONE, Script(None))
    assert looks(result) == ["search_own"] and result["projectId"] is None


# ── a search that begins while a model plans ─────────────────────────────────


async def begun(app, service, **more) -> tuple[list[str], dict, list]:
    """(what was searched while the model still planned, the result, what the library was asked)."""
    models, seen = Script(plan(call("search_project" if "project" in more else "search_own", "what our lantern costs"), simple=True)), []
    real = models.ask

    async def slow(purpose, *a, **kw):
        if purpose == "plan":
            await asyncio.sleep(0.8)
            seen.extend(service.queries)
        return await real(purpose, *a, **kw)
    models.ask = slow
    result, _ = await asked(app, LEANS, models, **more)
    return seen, result, service.queries


async def test_the_early_search_is_held_to_the_project_too(running, library, monkeypatch):
    app, http = running
    service = library(passages=[book_passage(1, "A lantern cost nine shillings then.")])
    key = await quotes(app, http)
    from app.local.ask import tools
    ran, real = [], tools.run

    async def run(c, look, limit):
        ran.append((c.tool, c.why))
        return await real(c, look, limit)
    monkeypatch.setattr(tools, "run", run)
    seen, result, queries = await begun(app, service, project=key, sources=("project",))
    assert {t for t, why in ran if why == "the question itself"} == {"recall_project_memory", "search_project"} and queries == [] and seen == []
    assert titles(result) == ["Quote"] and [t for t, _ in ran].count("search_project") == 1        # begun early, and not made twice
    ran.clear()
    seen, result, _ = await begun(app, service, project=key)
    assert len(seen) == 1 and {t for t, why in ran if why == "the question itself"} == {"recall_project_memory", "search_project", "search_own", "search_passages"}
    ran.clear()
    await begun(app, service)
    assert {t for t, why in ran if why == "the question itself"} == {"search_own", "search_passages"}


# ── a list that code reads ───────────────────────────────────────────────────


async def test_a_list_is_read_in_a_project_as_outside_but_not_when_it_is_held_to_it(running):
    app, http = running
    key = await quotes(app, http)
    await remind(app)
    for more in ({}, {"project": key}):
        models = Script(None)
        result, _ = await asked(app, LIST, models, **more)
        assert result["checks"].get("byCode") and "Wind the lantern clock" in result["answer"] and models.sees == [] and looks(result) == ["read_reminders"]
    held, _ = await asked(app, LIST, Script(None), project=key, sources=("project",))
    assert "clock" not in str(held) and not held["checks"].get("byCode") and "read_reminders" not in looks(held)
    assert graph.only_a_list(graph.Question(LIST, sources=("project", "reminders"), project=key)) is None


async def test_the_records_of_the_library_are_not_asked_when_it_is_held_to_the_project(running, library):
    app, http = running
    service = library(passages=[book_passage(1, "A red lantern cost nine shillings then.", title="Old prices")])
    key = await quotes(app, http)
    for question in ("Do I have a book on lanterns?", "What are the chapters of Old prices?", "What does Old prices say about lanterns?"):
        result, _ = await asked(app, question, Script(None), project=key, sources=("project",))
        assert service.calls() == [] and set(looks(result)) <= {"search_project", "recall_project_memory"}, question
        assert set(titles(result)) <= {"Quote"}
    await asked(app, "Do I have a book on lanterns?", Script(None), project=key)
    assert service.calls()                              # not held to it, the library is asked as it is outside


async def test_a_question_about_something_in_a_list_looks_in_the_project_first(running, monkeypatch):
    from app.local.ask import rules
    app, http = running
    key = await quotes(app, http)
    await remind(app)
    monkeypatch.setattr(rules, "lists", lambda _text: rules.Lists(call("read_reminders"), False))
    inside, _ = await asked(app, "When is the lantern clock wound?", Script(None), project=key)
    outside, _ = await asked(app, "When is the lantern clock wound?", Script(None))
    assert [t for t in looks(inside) if t != "recall_project_memory"] == ["search_project", "read_reminders"] and looks(outside) == ["read_reminders"]


# ── one beginning for every step ─────────────────────────────────────────────


async def test_the_passages_come_first_and_the_same_in_every_step_with_the_wishes_after_them(running, library):
    app, http = running
    library(passages=[book_passage(n, f"Fact {n} of a red lantern. " + f"word{n} " * 400) for n in range(1, 7)])
    key = await quotes(app, http)
    await put_in(app, key, await document(app, "Lantern book", *(f"Red lantern costs, chapter {n}. " + f"thing{n} " * 200 for n in range(8))))
    for wishes in ("Short sentences.", "w" * 8000):
        await http.patch(f"/v1/projects/{key}", json={"instructions": wishes})
        models = Script(plan(call("search_project", "lantern"), call("search_passages", "red lantern"), parts=["the cost", "the maker"]))
        await asked(app, LEANS, models, project=key)
        read = {p: user for p, _, user in models.sees if p != "plan"}
        beginning = read["verify"].partition("\nClaims:")[0]
        assert beginning.count("\n\n[") == 8 and set(read) == {"reflect", "write", "verify", "suggest"} and all(user.startswith(beginning) for user in read.values())
        assert read["write"].index("[1]") < read["write"].index(f"Question: {LEANS}") < read["write"].index(wishes)
        assert read["write"].endswith("cite every factual sentence with its passage number.")
        assert all(wishes not in user for p, user in read.items() if p != "write") and len(read["write"]) < 22_000


# ── nothing more is asked outside ────────────────────────────────────────────


async def statements(app, work) -> list[str]:
    """What the database was asked while this was done."""
    import psycopg
    said, real = [], psycopg.AsyncConnection.execute

    async def execute(self, query, *a, **kw):
        said.append(" ".join(str(query).split()))
        return await real(self, query, *a, **kw)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(psycopg.AsyncConnection, "execute", execute)
        await work()
    return said


async def test_a_question_outside_a_project_asks_the_database_nothing_about_projects(running):
    app, http = running
    await quotes(app, http)
    first, _ = await asked(app, ALONE, Script(None))
    said = await statements(app, lambda: asked(app, ALONE, Script(None), thread=first["id"]))
    asked_of_projects = [s for s in said if "FROM projects WHERE id" in s or "project_sources" in s or "scope = 'project'" in s]
    assert asked_of_projects == [] and sum("ask_runs" in s for s in said) == 5       # begin, the conversation, the kind of request, history and save


async def test_a_session_goes_on_in_its_project_and_an_archived_one_does_not(running):
    app, http = running
    key = await quotes(app, http)
    first, _ = await asked(app, ALONE, Script(None), project=key)
    again, _ = await asked(app, ALONE, Script(None), thread=first["id"])
    assert again["projectId"] == key and again["threadId"] == first["id"] and looks(again)[0] in ("search_project", "recall_project_memory")
    await http.patch(f"/v1/projects/{key}", json={"archived": True})
    before = await fetch(app, "SELECT count(*) FROM ask_runs")
    events = frames((await http.post("/v1/ask", json={"question": ALONE, "threadId": first["id"]})).text)
    assert events[-1]["type"] == "error" and "archived" in events[-1]["text"] and await fetch(app, "SELECT count(*) FROM ask_runs") == before


def test_a_project_without_wishes_adds_no_word():
    assert Project("p", "x", "  ").told() == ("", "")


# ── what the project remembers ───────────────────────────────────────────────


async def test_the_memory_is_there_whoever_plans_and_only_its_own(running, monkeypatch):
    app, http = running
    key, other = await project(http), await project(http, "Other")
    await note(app, key, "The red lantern costs four euros")
    await note(app, other, "The red lantern costs nine euros")
    from app.local.memory_store.projects import ProjectMemory
    asked_for, real = [], ProjectMemory.recall_in

    async def recall(self, project, *a, **kw):
        asked_for.append(project)
        return await real(self, project, *a, **kw)
    monkeypatch.setattr(ProjectMemory, "recall_in", recall)
    for question, models in ((ALONE, Script(None)), ("Did we say what our red lantern costs?", Script(plan(call("search_own", "our red lantern costs"), simple=True)))):
        for sources in ((), ("project",)):
            result, _ = await asked(app, question, models, project=key, sources=sources)
            models.writes.append("It is so [1].")
            said = str(models.sees)
            assert "four euros" in said and "nine euros" not in said and looks(result)[0] == "recall_project_memory"
    assert asked_for == [key] * 4                                   # looked up once for each question
    outside = Script(None)
    await asked(app, ALONE, outside)
    assert "four euros" not in str(outside.sees) and len(asked_for) == 4


async def test_remember_and_forget_come_before_every_quick_way(running, monkeypatch):
    app, http = running
    key = await quotes(app, http)
    await remind(app)
    planned, _ = await asked(app, f"Remember that we decided on red. {ALONE}", Script(None), project=key)
    assert planned["steps"][0]["name"] == "remember" and "Quote" in titles(planned)

    async def never(*_a, **_k):
        raise AssertionError("nothing is looked up for this")
    monkeypatch.setattr(graph, "survey", never)
    models = Script(None)
    both, _ = await asked(app, "Remember that the walk is on 3 March. What reminders do I have?", models, project=key)
    assert set(await remembered(http, key)) == {"We decided on red", "The walk is on 3 March"} and both["checks"]["byCode"] and "Wind the lantern clock" in both["answer"] and models.sees == []
    for text, sources in (("Forget that the walk is on 3 March", ()), ("Remember that the walk is on 4 April", ("project",))):
        result, events = await asked(app, text, Script(None), project=key, sources=sources)
        assert result["sources"] == [] and events[-1]["type"] == "done" and not any(e["type"] == "doing" for e in events)
    assert set(await remembered(http, key)) == {"We decided on red", "The walk is on 4 April"}


async def test_code_calls_a_part_covered_only_by_what_answers_it_or_says_that_it_is_not_confirmed(running):
    app, http = running
    question = "Who prints the lantern paper?"
    for kind, source, covered in (("fact", "session", True), ("fact", "turn", True), ("question", "session", False), ("question", "turn", False)):
        key = await project(http)
        await note(app, key, "The Lyon mill prints the lantern paper" if kind == "fact" else "Who prints the lantern paper", kind=kind, source=source)
        models = Script(None, reflects=[{1: PartSeen(part=1, covered=False, search="lantern paper printer")}])
        await asked(app, question, models, project=key, sources=("project",))
        assert (models.saw("reflect") == []) is covered, (kind, source)
        assert ("not confirmed by the person" in models.saw("write")[0]) is (source == "session" and kind == "fact")
    marked = {"title": "Project memory", "section": "", "text": "Noted from an earlier session, not confirmed by the person: The Lyon mill prints the lantern paper", "ref": {"inferred": True}}
    bare = marked | {"text": "The Lyon mill prints the lantern paper"}
    assert nodes._has_its_words(question, [marked]) == [1] and nodes._has_its_words(question, [bare]) == []
