"""When memory is asked, what is close enough, and the record of what was used (VOX-AGT-023). Synthetic text."""
from __future__ import annotations

import pytest

from app.local.memory_store import records as r
from app.local.memory_store import service, upkeep, when
from tests.agents.helpers import MARKER
from tests.memory.test_memory_behaviour import Drawer, _fact, app, memory  # noqa: F401 - fixtures
from tests.memory.test_recall import keep
from tests.test_client_turns import engine, model, rows, said, say  # noqa: F401 - fixture


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as found:
        yield found


async def uses(app, http, **query) -> list[dict]:  # noqa: F811
    await service.settle(app)
    return (await http.get("/v1/memory/uses", params=query)).json()["uses"]


# ── the rules ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("text", "look", "rule"), [
    ("Hey Vox, how are you?", False, "greeting"), ("Thanks, that's all", False, "greeting"),
    ("a little slower please", False, "control"), ("What time is it?", False, "clock"),
    ("What is 18 percent of 240?", False, "sum"), ("What is the capital of France?", False, "general"),
    ("Tell me a joke", False, "general"), ("What is a passport?", False, "general"), ("How do routers work?", False, "general"),
    ("What is a good present for my sister?", True, "personal"), ("How does Priya like her tea?", True, "unsure"),
    ("What is the capital of my company?", True, "personal"), ("Hello Theo", True, "unsure"),
    ("What time is it when Theo comes?", True, "unsure"), ("How old is Milo now?", True, "unsure"),
    ("What am I allergic to?", True, "personal"), ("Is that before the school play?", True, "personal")])
def test_a_rule_says_whether_to_look(text, look, rule):
    assert when.decide(text) == when.Decision(look, rule)


@pytest.mark.parametrize(("rule", "words", "near", "enough"), [
    ("personal", 0.2, 0.0, True), ("personal", 0.0, 0.49, True), ("personal", 0.0, 0.47, False),
    ("unsure", 0.5, 0.69, False), ("unsure", 0.51, 0.0, True), ("unsure", 0.0, 0.7, True)])
def test_what_is_close_enough(rule, words, near, enough):
    assert when.close_enough(rule, words=words, near=near) is enough


@pytest.mark.parametrize(("question", "content", "subject", "named"), [
    ("Write a sentence about the food Nora must not eat", "Nora is allergic to peanuts", None, True),
    ("Can Nora's friend come?", "is allergic to peanuts", "nora", True),
    ("Can Milo have peanuts?", "Nora is allergic to peanuts", None, False),
    ("What language do they speak in France?", "My sister lives in France", None, False),
    ("How is my bike?", "My bike is green", None, False), ("Is she Norah?", "Nora is tall", None, False)])
def test_an_item_about_the_one_who_is_named_is_let_in(question, content, subject, named):
    assert when.named(question, content=content, subject=subject) is named


# ── the record of an answer ──────────────────────────────────────────────────────────────


async def test_each_answer_says_what_it_used_and_why_it_looked(running, model):  # noqa: F811
    app, http = running  # noqa: F811
    (nuts, _bike) = await keep(app, "I am allergic to walnuts", "My bike is green")
    model.reply = ["Better not."]
    answer = await say(http, "Can I eat this walnut cake?")
    assert answer["memoryUsed"] == [nuts.id]
    (use,) = await uses(app, http, turnId=answer["turnId"])
    assert (use["agent"], use["looked"], use["rule"], use["found"]) == ("engine", True, "personal", 1)
    assert use["items"] == [{"id": nuts.id, "content": "I am allergic to walnuts", "state": "active"}]

    model.reply = ["Paris."]
    plain = await say(http, "What is the capital of France?", answer["sessionId"])
    assert "memoryUsed" not in plain
    (use,) = await uses(app, http, turnId=plain["turnId"])
    assert (use["looked"], use["rule"], use["items"]) == (False, "general", [])

    read_out = await say(http, "what do you remember about me")
    assert len(read_out["memoryUsed"]) == 2
    (use,) = await uses(app, http, turnId=read_out["turnId"])
    assert use["rule"] == "asked"

    await http.delete(f"/v1/memory/{nuts.id}")
    (use,) = await uses(app, http, turnId=answer["turnId"])
    assert use["items"] == [{"id": nuts.id, "content": None, "state": "deleted"}]
    assert (await http.get("/v1/memory/uses")).status_code == 400


async def test_the_capital_of_france_is_given_nothing_whatever_is_stored(running, model):  # noqa: F811
    app, http = running  # noqa: F811
    await keep(app, "My sister lives in France", "The capital of France is on my list for May", "France France capital")
    model.reply = ["Paris."]
    await say(http, "What is the capital of France?")
    assert "told you these facts before" not in f"{model.asked[-1]['system']} {model.asked[-1]['note'] or ''}"


async def test_the_record_holds_no_word(running, model):  # noqa: F811
    app, http = running  # noqa: F811
    await keep(app, f"My {MARKER} is red")
    model.reply = ["Yes."]
    await say(http, f"Is my {MARKER} fast?")
    await service.settle(app)
    kept = await rows(app, "SELECT row_to_json(u)::text FROM memory_uses u")
    assert len(kept) == 1 and MARKER not in str(kept)


async def test_an_old_record_goes(app, memory):  # noqa: F811
    await memory.note_use(r.Use(agent="engine", looked=False, rule="clock", turn_id="t"))
    app.state.clock.forward(days=r.USE_DAYS + 1)
    await memory.expire()
    assert await memory.uses(turn_id="t") == []


# ── for a role ───────────────────────────────────────────────────────────────────────────


async def test_an_item_says_whom_it_is_about_who_said_it_and_when(memory):  # noqa: F811
    async def words(**kw) -> str:
        return (await memory.write(r.NewItem(**{"scope": "person", "type": "episodic", "source_kind": "turn", **kw}),
                                   flagged=False)).introduced

    nora = await words(content="Nora is allergic to peanuts", type="semantic", subject="Nora", predicate="allergy")
    milo = await words(content="Milo is allergic to eggs", type="semantic", subject="Milo", predicate="allergy")
    assert nora.startswith("[about nora; the person said it, 20") and nora.endswith("] Nora is allergic to peanuts")
    assert milo.startswith("[about milo; the person said it, 20")
    assert (await words(content="Bins go out on Friday", scope="tenant")).startswith("[about the household; the person said it")
    assert (await words(content="A quiet week", source_kind="agent", scope="agent", agent="writer", written_by="writer")
            ).startswith("[the writer concluded it, ")
    assert (await words(content="The shop closes at six", source_kind="mail")).startswith("[from mail, ")


async def test_a_role_saying_a_fact_again_does_not_confirm_it(app, memory):  # noqa: F811
    app.state.providers["llm"] = Drawer({"facts": [_fact()]})
    for night in range(5):
        await memory.write(r.NewItem(scope="tenant", type="episodic", source_kind="agent", written_by="researcher",
                                     content=f"Ann swims on Mondays, as noted {night}"), flagged=False)
        await upkeep.consolidate(app)
        app.state.clock.forward(days=1)
    (fact,) = await memory.items(type="semantic")
    assert fact.state == "quarantined"                                  # given five times, by nobody who knows
    for night in range(2):
        await memory.write(r.NewItem(scope="tenant", type="episodic", source_kind="turn", content=f"Ann swam {night}"),
                           flagged=False)
        await upkeep.consolidate(app)
    (fact,) = await memory.items(type="semantic")
    assert fact.state == "active"


@pytest.mark.parametrize("change", ["nothing", "corrected", "deleted", "contradicted", "something else"])
async def test_what_a_run_was_given_is_checked_for_being_current(memory, change):  # noqa: F811
    fact = {"scope": "person", "type": "semantic", "subject": "class", "predicate": "day"}
    held = await memory.write(r.NewItem(**fact, content="The class is on Monday", source_kind="owner"), flagged=False)
    other = await memory.write(r.NewItem(scope="person", type="episodic", content="The bike is green", source_kind="turn"), flagged=False)
    await memory.note_use(r.Use(agent="writer", looked=True, rule="personal", found=1, item_ids=(held.id,), run_id="run-1"))
    if change == "corrected":
        await memory.correct(held.id, "The class is on Tuesday")
    elif change == "deleted":
        await memory.delete(held.id)
    elif change == "contradicted":
        again = await memory.write(r.NewItem(**fact, content="The class is on Friday", source_kind="turn"), flagged=False)
        assert again.state == "conflict"
    elif change == "something else":
        await memory.delete(other.id)
    assert await memory.still_current("run-1") is (change in ("nothing", "something else"))
    assert await memory.still_current("a run that was given nothing")
