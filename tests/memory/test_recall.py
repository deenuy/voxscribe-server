"""What the assistant remembers, in a conversation (VOX-RPL-006 items 9 to 12): the rules, what may take part and
what never does, and that a turn does not wait for it. The real app with a scripted reply model; synthetic text."""
from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest

from app.local import tenancy
from app.local.memory_store import recall, service
from app.local.memory_store import records as r
from app.local.memory_store.store import MemoryStore
from tests.agents.helpers import MARKER
from tests.test_client_turns import engine, model, rows, said, say  # noqa: F401 - fixture
from tests.test_tenancy import keys, tenant_engine  # noqa: F401 - fixtures
from tests.voice.unit.tool_fakes import load_profile


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as found:
        yield found


def item(content, source="turn", **kw) -> r.NewItem:
    return r.NewItem(**{"scope": "person", "type": "episodic", "source_kind": source, "content": content, **kw})


async def keep(app, *contents, **kw) -> list[r.Item]:
    return [await MemoryStore.for_app(app).write(item(c, **kw), flagged=False) for c in contents]


def shown(model, turn: int = -1) -> str:  # noqa: F811
    """Everything the reply model was given for a turn besides the person's words and the history."""
    asked = model.asked[turn]
    return f"{asked['system']} {asked['note'] or ''}"


# ── the rules ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("text", "topic", "sure"), [
    ("What do you remember about me?", None, True), ("what do you know about me", None, True),
    ("What have I told you?", None, True),
    ("what did I tell you about the dentist", "the dentist", True),
    ("Do you remember my sister's name?", "my sister's name", True),
    ("do you know where I parked", "I parked", True),
    ("what's my name", "my name", True),
    ("Hey Vox, when is my pottery class?", "my pottery class", False),
    ("where is the spare key", "the spare key", False),
    ("do you remember the moon landing", "the moon landing", False),
])
def test_a_question_about_memory_is_known_by_rule(text, topic, sure):
    asked = recall.match(text)
    assert (asked.topic, asked.sure) == (topic, sure)


@pytest.mark.parametrize("text", [
    "what do you know about dinosaurs", "do you know what time it is", "do you know a good joke", "how is my sister",
    "what should I cook tonight", "do you remember that", "I remember my sister", "tell me about my options"])
def test_an_ordinary_question_is_not(text):
    assert recall.match(text) is None


@pytest.mark.parametrize(("content", "words", "new"), [
    ("My pottery class is on Monday at six", "No, it's Tuesday now.", "My pottery class is on Tuesday at six"),
    ("My pottery class is on Monday", "it's Tuesday now", "My pottery class is on Tuesday"),
    ("My cousin lives in Tromso", "no, she lives in Narvik now", "My cousin lives in Narvik"),
    ("My cousin lives in Tromso", "actually it's Narvik", "My cousin lives in Narvik"),
    ("My sister's name is Ann", "No, it's Anna.", "My sister's name is Anna"),
    ("My dentist is Dr Lee", "no, my dentist is Dr Patel", "My dentist is Dr Patel"),
    ("The spare key is under the blue pot", "it's in the shed now", "The spare key is in the shed"),
    *((c, w, None) for c, w in (
        ("My class is on Monday", "it's cold now"), ("My class is on Monday", "no, thanks"),
        ("My class is on Monday", "No, that's all"), ("My sister lives in Oslo", "no, it's fine"),
        ("My sister lives in Oslo", "no, she's wonderful"), ("I am allergic to nuts", "actually I'm going home now"),
        ("My class is on Monday", "no, is it on Tuesday?"), ("My class is on Monday", "what about Tuesday")))])
def test_a_correction_is_read_by_rule_or_not_at_all(content, words, new):
    assert recall.corrected(content, words) == new


@pytest.mark.parametrize(("content", "source", "line"), [
    ("My sister lives in Oslo", "turn", "You told me that your sister lives in Oslo."),
    ("I was born in May and we moved.", "turn", "You told me that you were born in May and you moved."),
    ("You are called Vox", "turn", "You told me that I am called Vox."),
    ("Lives in Molde", "owner", "You told me: Lives in Molde."),
    ("The harbour office opens at nine", "mail", "You confirmed that the harbour office opens at nine."),
])
def test_a_remembered_thing_is_said_back_as_what_it_is(content, source, line):
    fields = {f: None for f in r.Item.__dataclass_fields__}
    assert recall.spoken(r.Item(**{**fields, "content": content, "source_kind": source})) == line


# ── across conversations ─────────────────────────────────────────────────────────────────


async def test_what_was_told_is_there_in_the_next_conversation_and_a_correction_stays(running, model):  # noqa: F811
    app, http = running
    first = await say(http, "Remember that my pottery class is on Monday")
    await say(http, "goodbye", first["sessionId"])
    second = await say(http, "When is my pottery class?")
    assert (second["route"], said(second)) == ("recall", "You told me that your pottery class is on Monday.")
    assert second["sessionId"] != first["sessionId"]
    fixed = await say(http, "No, it's Tuesday now", second["sessionId"])
    assert said(fixed) == "Changed in memory. You told me that your pottery class is on Tuesday."
    third = await say(http, "What do you remember about me?")
    assert said(third) == "You told me that your pottery class is on Tuesday."
    assert model.asked == []
    assert await rows(app, "SELECT content, state, trust FROM memory_items ORDER BY created_at") == [
        ("My pottery class is on Monday", "superseded", "user_stated"),
        ("My pottery class is on Tuesday", "active", "owner_asserted")]
    calls = await rows(app, "SELECT tool, status, args::text FROM tool_calls ORDER BY called_at")
    assert [(t, s) for t, s, _ in calls] == [("memory.remember", "executed"), ("memory.recall", "executed"),
                                             ("memory.correct", "executed"), ("memory.recall", "executed")]
    assert "pottery" not in str(calls)


async def test_a_correction_counts_only_right_after_and_never_puts_in_a_secret(running, model):  # noqa: F811
    app, http = running
    await keep(app, "My locker is on the left")
    s = (await say(http, "do you remember my locker"))["sessionId"]
    refused = await say(http, "no, my locker password is swordfish", s)
    assert said(refused) == "I couldn't change that. You can do it on the Memory screen."
    await say(http, "do you remember my locker", s)
    model.reply = ["Okay."]
    await say(http, "how are you", s)
    assert (await say(http, "no, it's on the right", s))["route"] == "llm"
    assert await rows(app, "SELECT content FROM memory_items") == [("My locker is on the left",)]


async def test_nothing_there_is_said_and_never_made_up(running, model):  # noqa: F811
    app, http = running
    nothing = await say(http, "What do you remember about me?")
    assert said(nothing) == recall.NOTHING
    for text in ("what's my sister's name", "what did I tell you about my canoe", "do you remember where I parked"):
        assert said(await say(http, text)) == recall.MISSING
    await keep(app, "My sister lives in Oslo")
    assert said(await say(http, "Do you remember my sister's name?")) == (
        "I don't have exactly that. You told me that your sister lives in Oslo.")
    assert said(await say(http, "What's my name?")) == recall.MISSING            # a sister's is not mine
    assert model.asked == []


async def test_what_this_conversation_holds_is_left_to_it(running, model):  # noqa: F811
    _app, http = running
    model.reply = ["Nice."]
    s = (await say(http, "Hi, my name is Priya."))["sessionId"]
    for n in range(7):
        await say(http, f"Tell me something about number {n}", s)
    model.reply = ["Priya."]
    answer = await say(http, "What's my name?", s)
    assert (answer["route"], said(answer)) == ("llm", "Priya.")


# ── what may take part ───────────────────────────────────────────────────────────────────


async def test_only_what_the_person_stated_or_confirmed_takes_part(running, model):  # noqa: F811
    app, http = running
    memory = MemoryStore.for_app(app)
    await keep(app, "The lamp was sold", source="mail")
    await keep(app, "The lamp is ugly", source="agent", written_by="writer")
    await keep(app, "The lamp is the researcher's", source="agent", scope="agent", agent="researcher", written_by="researcher")
    held = await memory.write(item("The lamp code is a secret"), flagged=True)
    model.reply = ["It gives light."]
    for text in ("what does a lamp do", "where is the lamp"):
        await say(http, text)
        assert "lamp" not in shown(model).lower()
    assert said(await say(http, "what is the lamp code")) == recall.WAITING
    assert said(await say(http, "what do you remember about me")) == recall.ALL_WAITING
    await memory.confirm(held.id)
    assert said(await say(http, "what is the lamp code")) == "You told me that the lamp code is a secret."


async def test_the_reply_model_is_given_little_and_only_what_bears_on_the_turn(running, model):  # noqa: F811
    app, http = running
    await keep(app, "I am allergic to walnuts", "My bike is green", *(f"I like walnut cake number {n} " + "x" * 90 for n in range(9)))
    model.reply = ["Sure."]
    s = (await say(http, "Can I eat this walnut cake?"))["sessionId"]
    block = shown(model).partition("told you these facts before")[2]
    assert "walnut" in block and "bike" not in block
    assert block.count('- "') <= recall.REPLY_ITEMS and len(block) < recall.REPLY_CHARS + 200
    await say(http, "What is the capital of Peru?", s)
    assert "told you these facts before" not in shown(model)
    assert await rows(app, "SELECT count(*) FROM memory_events WHERE operation = 'read' AND item_ids = '{}'") == [(0,)]


async def test_a_turn_does_not_wait_for_the_embedding_model(running, model):  # noqa: F811
    app, http = running
    await keep(app, "I am allergic to walnuts")

    def slow(_texts):
        time.sleep(0.6)
        raise ConnectionError

    app.state.providers["embedding_provider"].embed = slow
    started = time.monotonic()
    block = await recall.for_reply(app, "Can I eat this walnut cake?")
    assert "walnuts" in block.text and time.monotonic() - started < 0.4
    await asyncio.sleep(0.6)


async def test_a_memory_that_does_not_answer_leaves_the_reply_alone(running, model, monkeypatch):  # noqa: F811
    async def down(*_a, **_k):
        raise ConnectionError

    _app, http = running
    monkeypatch.setattr(MemoryStore, "has_stated", down)
    model.reply = ["Paris."]
    assert said(await say(http, "What is the capital of France?")) == "Paris."


@pytest.mark.parametrize("fault", ["raises", "hangs"])
async def test_a_question_is_answered_when_the_look_up_fails(running, model, monkeypatch, fault):  # noqa: F811
    async def broken(*_a, **_k):
        if fault == "hangs":
            await asyncio.sleep(30)
        raise ConnectionError

    _app, http = running
    monkeypatch.setattr(MemoryStore, "lexemes", broken)
    model.reply = ["Rome."]
    everyday = await say(http, "What is the capital of Italy?")
    assert (everyday["route"], said(everyday)) == ("llm", "Rome.")
    assert said(await say(http, "What did I tell you about my canoe?")) == recall.CANNOT_LOOK
    assert len(model.asked) == 1            # a model that knows nothing of it is not asked to answer


@pytest.mark.parametrize("mode", ["senior_care", "classroom"])
async def test_other_products_have_none_of_it(running, mode):
    app, _http = running
    await keep(app, "I am allergic to walnuts")
    app.state.profile, app.state.gate_policy = load_profile(mode), None
    assert await recall.for_reply(app, "Can I eat this walnut cake?") is None
    dialog = recall.RecallDialog(app)
    assert await dialog.handle("what do you remember about me", session_id="s", turn_id="t", history=None, facts=None) is None


async def test_one_person_never_hears_anothers(tenant_engine):  # noqa: F811
    _client, app, as_user = tenant_engine
    as_user("recall-ann"), as_user("recall-bob")
    with tenancy.tenant_scope(tenancy.tenant_key("recall-ann")):
        await keep(app, f"My {MARKER} is red")
    with tenancy.tenant_scope(tenancy.tenant_key("recall-bob")):
        assert not await MemoryStore.for_app(app).has_stated()          # makes the schema, as a session does
        assert await recall.for_reply(app, f"a {MARKER}") is None
        dialog = recall.RecallDialog(app)
        assert await dialog.handle(f"do you remember my {MARKER}", session_id="s", turn_id="t", history=None,
                                   facts=None) == [recall.MISSING]


async def test_no_remembered_word_is_in_a_log_or_an_event(running, model, caplog):  # noqa: F811
    app, http = running
    with caplog.at_level(logging.DEBUG, logger="app"):
        await keep(app, f"My {MARKER} is red")
        s = (await say(http, f"what is my {MARKER}"))["sessionId"]
        await say(http, "no, it's green", s)
        model.reply = ["Yes."]
        await say(http, f"tell me about a {MARKER}")
    await service.settle(app)
    events = await rows(app, "SELECT row_to_json(e)::text FROM memory_events e")
    assert len(events) >= 4 and MARKER not in json.dumps(events) and MARKER not in caplog.text
