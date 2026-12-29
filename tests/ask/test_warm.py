"""The opener and the closer of Ask (VOX-PSN-006): off means unchanged, the name at most once, a closer only with one offer behind it.
Invented person and words; no model is asked and nothing is searched."""
from __future__ import annotations

import uuid

from app.local.ask import aims, cards, talk, warm
from app.local.ask.store import AskStore
from app.local.people import People
from app.local.personal_style import store as style_store
from app.local.personal_style.store import Styles, told
from app.local.personal_style.words import Style
from app.local.tools import builtin
from tests.ask.conftest import do, fetch

LOOK = {"kind": "research", "ask": "jobs in Lyon"}
NOT_NOW = {"kind": "no"}


async def answered(app, text: str, *, options=(), intent: str = aims.LOOKUP) -> tuple[str, str]:
    """A finished answer, as Ask keeps it, with a card when options are given. Returns (run, thread)."""
    store = AskStore(app.state.store.pool)
    run = str(uuid.uuid4())
    thread, _, _ = await store.begin(run, text, None, ())
    await store.way(run, intent, None)
    await store.save(run, {"answer": "Here is what I found.", "sources": [], "steps": [], "checks": {"answered": True}, "gaps": [], "notices": [], "blocks": [],
                           "followUps": [], "ms": 5}, "")
    if options:
        await store.put_card(run, cards.make("Shall I look on the web?", list(options)))
    return run, thread


async def greeted(app, monkeypatch, *, greetings: str = "warm", use_name: bool = True) -> None:
    monkeypatch.setattr(app.state.settings, "warmth", True)
    await Styles.for_app(app).save(Style(greetings=greetings, use_name=use_name, preferred_name="Mara"))


async def test_off_says_nothing_and_the_answer_is_as_it_was(running, monkeypatch):
    app, _ = running
    run, thread = await answered(app, "What is in my notes?", options=[("Yes, look on the web", LOOK), ("Not now", NOT_NOW)])
    await Styles.for_app(app).save(Style(greetings="warm", preferred_name="Mara"))           # chosen, but the engine has it off
    assert await warm.opener(app, run, thread, aims.LOOKUP, "What is in my notes?") == ""
    assert await warm.closer(app, run, {"checks": {"answered": True}, "intent": aims.LOOKUP}) == ""
    assert (await AskStore(app.state.store.pool).run(run))["closer"] is None


async def test_the_opener_names_the_person_once_and_only_from_the_settings(running, monkeypatch):
    app, _ = running
    await greeted(app, monkeypatch)
    run, thread = await answered(app, "Find jobs in Lyon", intent=aims.RESEARCH)
    assert await warm.opener(app, run, thread, aims.RESEARCH, "Find jobs in Lyon") == "On it, Mara. I'm looking this up."
    await greeted(app, monkeypatch, use_name=False)
    assert await warm.opener(app, run, thread, aims.RESEARCH, "Find jobs in Lyon") == "On it. I'm looking this up."


async def test_a_told_thing_gets_got_it_and_no_closer(running, monkeypatch):
    app, _ = running
    await greeted(app, monkeypatch)
    run, thread = await answered(app, "I slept badly", options=[("Yes, look on the web", LOOK)], intent=aims.TALK)
    assert await warm.opener(app, run, thread, aims.TALK, "I slept badly") == "Got it, Mara."
    assert await warm.closer(app, run, {"checks": {"answered": True}, "intent": aims.TALK}) == ""
    for said in ("Good evening Vox, how are you?", "I feel sad, my dog passed away", "yes"):
        assert await warm.opener(app, run, thread, aims.TALK, said) == ""                      # the reply itself answers these


async def test_nothing_is_said_for_words_about_something_hard_or_outside_the_personal_product(running, monkeypatch):
    app, _ = running
    await greeted(app, monkeypatch)
    run, thread = await answered(app, "Find jobs in Lyon")
    monkeypatch.setattr(talk, "in_danger", lambda _text: True)
    assert await warm.opener(app, run, thread, aims.LOOKUP, "Find jobs in Lyon") == ""
    monkeypatch.setattr(talk, "in_danger", lambda _text: False)
    monkeypatch.setattr(style_store, "product_mode", lambda _app: "classroom")
    assert await warm.opener(app, run, thread, aims.LOOKUP, "Find jobs in Lyon") == ""


async def test_a_closer_comes_only_with_one_offer_behind_it_and_is_kept(running, monkeypatch):
    app, _ = running
    await greeted(app, monkeypatch)
    run, _ = await answered(app, "Find jobs in Lyon", options=[("Yes, look on the web", LOOK), ("Not now", NOT_NOW)])
    line = await warm.closer(app, run, {"checks": {"answered": True}, "intent": aims.LOOKUP})
    assert line == "Want me to look on the web for that?"
    assert (await AskStore(app.state.store.pool).run(run))["closer"] == line
    two, _ = await answered(app, "Find jobs", options=[("Yes, look on the web", LOOK), ("Show me the first one now", {"kind": "routine_now", "id": "x"})])
    assert await warm.closer(app, two, {"checks": {"answered": True}, "intent": aims.LOOKUP}) == ""
    bare, _ = await answered(app, "What is in my notes?")
    assert await warm.closer(app, bare, {"checks": {"answered": True}, "intent": aims.LOOKUP}) == ""
    assert await warm.closer(app, run, {"checks": {"answered": False}, "intent": aims.LOOKUP}) == ""


async def test_light_says_the_opener_and_no_closer(running, monkeypatch):
    app, _ = running
    await greeted(app, monkeypatch, greetings="light")
    run, thread = await answered(app, "Find jobs", options=[("Yes, look on the web", LOOK)], intent=aims.RESEARCH)
    assert await warm.opener(app, run, thread, aims.RESEARCH, "Find jobs") != ""
    assert await warm.closer(app, run, {"checks": {"answered": True}, "intent": aims.RESEARCH}) == ""


async def test_a_calendar_action_waiting_gets_its_offer_and_is_left_as_it_was(running, monkeypatch):
    app, _ = running
    await greeted(app, monkeypatch)
    run, _ = await answered(app, "Book a meeting")
    action = str(uuid.uuid4())
    await do(app, "INSERT INTO ask_actions (id, run_id, tool, args) VALUES (%s, %s, %s, %s::jsonb)", action, run, builtin.APPLE_CREATE_EVENT, '{"title": "Lunch"}')
    assert await warm.closer(app, run, {"checks": {"answered": True}, "intent": aims.ACTION}) == "Want me to add it to your calendar?"
    assert await fetch(app, "SELECT state, args->>'title' FROM ask_actions WHERE id = %s", action) == [("waiting", "Lunch")]


async def test_the_model_instructions_drop_the_name_only_when_a_greeting_is_on(running, monkeypatch):
    app, _ = running
    await People.for_app(app).write(display_name="Mara Quill", given_name="Mara", family_name="Quill", email="mara@example.org")
    await Styles.for_app(app).save(Style(manner="Short answers, please.", greetings="warm", preferred_name="Mara"))
    assert "Their name is Mara" in await told(app)                                              # switch off: as it was
    monkeypatch.setattr(app.state.settings, "warmth", True)
    assert "Their name is" not in await told(app)                                              # on: the name comes from the templates only
    assert style_store.greets(app, Style(greetings="warm")) is True


async def test_the_preview_says_the_opener_and_closer_only_when_they_are_on(running, monkeypatch):
    app, _ = running
    draft = Style(greetings="warm", preferred_name="Mara")
    assert await warm.preview(app, draft) == ("", "")                                       # the engine has them off
    monkeypatch.setattr(app.state.settings, "warmth", True)
    assert await warm.preview(app, draft) == ("Sure, Mara. Let me check that.", "Want me to look on the web for that?")
    assert await warm.preview(app, Style(greetings="light", preferred_name="Mara")) == ("Sure, Mara. Let me check that.", "")
    assert await warm.preview(app, Style()) == ("", "")
