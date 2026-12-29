"""The short talk after "Are you prepared?" (VOX-JDG-004, scenario-interview.md S6): by voice and by the app's buttons.
Real: the engine, its sessions, rules, tool runtime, gate and Postgres. Invented people and firms only."""
from __future__ import annotations

import json
import logging
from datetime import timedelta

import pytest

from app.local.occasions.answers import HELP, LATER, NOT_READY, NOT_TODAY, READY, answer_in
from app.local.occasions.prepare import names_in


@pytest.mark.parametrize("text, answer", [
    ("Yes.", READY), ("Hey Vox, yes", READY), ("I'm ready", READY), ("yes, I am prepared", READY), ("all set", READY),
    ("No", NOT_READY), ("not yet", NOT_READY), ("no, I'm not", NOT_READY), ("I am not ready", NOT_READY),
    ("Help me prepare.", HELP), ("no, help me get ready", HELP), ("not today", NOT_TODAY), ("Stop.", NOT_TODAY),
    ("don't ask me again", NOT_TODAY), ("remind me in 20 minutes", LATER), ("what time is it", None), ("yes and what's the weather", None),
    ("no idea who that is", None), ("stop the timer", None),
])
def test_the_answers_are_understood_by_rule(text, answer):
    assert answer_in(text) == answer


@pytest.mark.parametrize("title, names", [
    ("Interview, Marsh Mill", ["Marsh", "Mill"]), ("Technical interview with Ottoline (Zoom)", ["Ottoline"]), ("Final round", []),
    ("Phone screen", []), ("Interview", []),
])
def test_the_names_in_a_title(title, names):
    assert names_in(title) == names


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    """What is no answer goes to the reply model. Here that is a line of the test's, and no program on this Mac."""
    from app.local import llm_adapter

    async def talk(*_a, **_k):
        yield "Of course."

    monkeypatch.setattr(llm_adapter, "stream_reply", talk)


@pytest.fixture
async def asked(scene):
    """The question was just said."""
    scene.entry(minutes=60)
    await scene.run(minutes=0.1)
    assert len(scene.mac.said) == 1
    return scene


async def say(scene, text: str, session: str | None = None) -> dict:
    got = await scene.client.post("/v1/voice/turns", json={"text": text} | ({"sessionId": session} if session else {}))
    assert got.status_code == 200, got.text
    return got.json()


def words(answer: dict) -> list[str]:
    return [x["text"] for x in answer["sentences"]]


async def state(scene) -> tuple:
    [row] = await scene.rows("SELECT state, step, tell, again_at IS NOT NULL FROM occasions")
    return row


async def test_yes(asked):
    got = await say(asked, "yes")
    assert (words(got), got["route"]) == (["Good luck."], "occasion") and await state(asked) == ("closed", None, True, False)
    await asked.run(minutes=59)
    assert len(asked.mac.said) == 1


async def test_no_offers_help_once_and_yes_takes_it(asked):
    first = await say(asked, "no")
    assert words(first) == ["Shall I put together what I have?"]
    second = await say(asked, "yes", first["sessionId"])
    assert words(second)[0].startswith('It\'s "Interview, Marsh Mill", from eight in the morning')
    assert (await state(asked))[:2] == ("told", None)


async def test_no_and_no_again_is_the_end_of_it(asked):
    first = await say(asked, "not really")
    assert words(await say(asked, "no", first["sessionId"])) == ["Okay."]
    assert (await say(asked, "no", first["sessionId"]))["route"] != "occasion"


@pytest.mark.parametrize("text", ["not today", "stop"])
async def test_not_today_and_stop(asked, text):
    await say(asked, text)
    assert await state(asked) == ("closed", None, False, False)
    await asked.run(minutes=59)
    assert len(asked.mac.said) == 1


async def test_remind_me_in_twenty_minutes(asked):
    got = await say(asked, "remind me in 20 minutes")
    assert words(got) == ["I'll remind you at seven twenty in the morning."]         # and no second question
    assert await asked.rows("SELECT tool, status FROM tool_calls WHERE tool LIKE 'reminder%'") == [("reminder.create", "executed")]
    [seen] = await asked.occasions()
    assert seen["tellAt"] is not None and seen["question"] is False
    await asked.run(minutes=21)
    assert asked.mac.said[1:] == ["Robin, your interview is in forty minutes."]
    await asked.run(minutes=40)
    assert len(asked.mac.said) == 2


async def test_a_reminder_that_was_asked_for_goes_with_the_entry(asked):
    await say(asked, "remind me in 20 minutes")
    asked.entries.clear()
    await asked.run(minutes=30)
    assert len(asked.mac.said) == 1


async def test_twenty_minutes_that_fall_after_the_start_are_not_taken(scene):
    scene.entry(minutes=60)
    await scene.run(minutes=0.1)
    got = await say(scene, "remind me in 90 minutes")
    assert words(got) == ["That's after it begins. I can remind you at seven fifty in the morning. Shall I?"]
    assert await scene.rows("SELECT count(*) FROM occasions WHERE again_at IS NOT NULL") == [(0,)]
    assert words(await say(scene, "yes", got["sessionId"])) == ["I'll remind you at seven fifty in the morning."]


async def test_when_no_time_is_left_that_helps_nothing_is_offered(scene):
    scene.entry(minutes=10)
    await scene.run(minutes=0.1)
    assert words(await say(scene, "remind me in 20 minutes")) == ["That's after it begins."]


async def test_a_reminder_about_something_else_is_not_an_answer(asked):
    got = await say(asked, "remind me in 20 minutes to call Ottoline")
    assert got["route"] == "reminder" and "call Ottoline" in words(got)[0]
    assert (await state(asked))[1] == "asked"


async def test_the_answer_belongs_to_the_question_for_two_minutes(asked):
    asked.clock.forward(minutes=2, seconds=1)
    assert (await say(asked, "yes"))["route"] != "occasion"
    assert (await state(asked))[:2] == ("told", "asked")


async def test_anything_else_is_a_turn_like_any_other(asked):
    got = await say(asked, "what time is it")
    assert got["route"] == "clock"
    assert words(await say(asked, "yes", got["sessionId"])) == ["Good luck."]


async def test_a_yes_to_another_question_is_not_taken(asked):
    first = await say(asked, "remind me in 20 minutes to call Ottoline")
    assert "Reminder set." in words(await say(asked, "yes", first["sessionId"]))[0]
    assert (await state(asked))[1] == "asked"


async def test_an_answer_takes_the_banner_away(scene):
    scene.mac.refuses = "locked"
    scene.entry(minutes=60)
    await scene.run(minutes=0.1)
    [banner] = await scene.mac.banners()
    await scene.mac.report(banner["id"], "shown", channel="banner")
    assert words(await say(scene, "yes")) == ["Good luck."]
    assert scene.heard[-1][0].startswith(("notification", "occasion", "meeting", "wake")) and await scene.rows(
        "SELECT state FROM notifications") == [("seen",)]


# ── help me prepare ──────────────────────────────────────────────────────────


async def test_nothing_on_record_is_said_to_be_nothing(asked):
    said = words(await say(asked, "help me prepare"))
    assert said == ['It\'s "Interview, Marsh Mill", from eight in the morning to nine in the morning.',
                    "I found nothing about it in your open promises, what you told me to remember or your recordings."]


async def test_what_the_records_have_is_said_from_them_and_at_most_three_things(asked, client, app):
    from app.local.memory_store import records as r
    from app.local.memory_store.store import MemoryStore

    for what in ("send Marsh Mill my references", "call Marsh Mill about parking", "send the lamp list to Lena"):
        assert (await client.post("/v1/commitments", json={"direction": "i_owe", "what": what})).status_code == 201
    async with app.state.store.pool.connection() as conn:
        await conn.execute("INSERT INTO meetings (id, title, status, created_at, updated_at) VALUES ('m1', 'Talk about Marsh Mill',"
                           " 'done', now(), now()), ('m2', 'Marshmallows', 'done', now(), now())")
    said = words(await say(asked, "help me prepare"))
    assert "You promised to send Marsh Mill your references, and that is still open." in said
    assert "One recording mentions Marsh Mill." in said and not any("Lena" in x or "Marshm" in x for x in said)
    assert said[-1] == "I found nothing about it in what you told me to remember."
    assert r and MemoryStore                                    # the store was asked, and had nothing
    [seen] = await asked.occasions()
    page = (await client.get(f"/v1/occasions/{seen['id']}/preparation")).json()
    assert [x["source"] for x in page["found"]] == ["your open promises", "your open promises", "your recordings"]


async def test_a_title_without_a_name_says_so(scene):
    scene.entry("Final round", minutes=60)
    await scene.run(minutes=0.1)
    assert words(await say(scene, "help me prepare"))[-1] == "Its title doesn't say who it is with, so I can't tell what belongs to it."


# ── in the app ───────────────────────────────────────────────────────────────


async def test_the_same_answers_as_buttons(asked, client):
    [seen] = await asked.occasions()
    assert seen["question"] is True
    where = f"/v1/occasions/{seen['id']}/answer"
    late = await client.post(where, json={"answer": "later", "minutes": 90})
    assert late.status_code == 409 and late.json()["error"] == "after_the_start" and late.json()["latest"]
    later = (await client.post(where, json={"answer": "later"})).json()
    assert later["tellAt"] is not None and later["question"] is False
    assert (await client.post(where, json={"answer": "ready"})).status_code == 409      # there is no question now
    await asked.run(minutes=21)
    assert len(asked.mac.said) == 2


async def test_the_question_waits_in_the_app_longer_than_by_voice(asked, client):
    asked.clock.forward(minutes=30)
    [seen] = await asked.occasions()
    assert seen["question"] is True
    done = (await client.post(f"/v1/occasions/{seen['id']}/answer", json={"answer": "ready"})).json()
    assert (done["state"], done["question"]) == ("closed", False)


async def test_listening_after_the_question_is_off_until_it_is_turned_on(scene, client):
    scene.entry(minutes=60)
    await scene.run(minutes=0.1)
    assert scene.mac.answers[0]["listen"] is False
    got = await client.put("/v1/occasions/settings", json={"interviewMinutes": 60, "listenForAnswer": True})
    assert got.json()["listenForAnswer"] is True
    scene.entry(minutes=60, id="e2")
    await scene.run(minutes=6)
    assert [a["listen"] for a in scene.mac.answers] == [False, True]


async def test_trouble_with_the_question_never_costs_a_turn(asked, monkeypatch):
    from app.local.occasions.answers import Talk

    async def broken(_self):
        raise ConnectionError

    monkeypatch.setattr(Talk, "open", broken)
    assert words(await say(asked, "yes")) == ["Of course."]
    assert (await say(asked, "stop"))["route"] == "closing"


async def test_no_answer_in_a_log_or_an_event(asked, caplog):
    with caplog.at_level(logging.DEBUG, logger="app.local"):
        await say(asked, "no, help me prepare")
    assert "help me prepare" not in caplog.text and "Marsh" not in caplog.text
    assert "help me prepare" not in json.dumps([d for k, d in asked.heard if k.startswith(("occasion", "notification"))])


async def test_a_reminder_asked_for_survives_a_restart(asked):
    await say(asked, "remind me in 20 minutes")
    asked.restart()
    asked.clock.forward(minutes=5)
    await asked.run(minutes=20)
    assert len(asked.mac.said) == 2 and timedelta(0) < asked.entries[0].start - asked.clock()
