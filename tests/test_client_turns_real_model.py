"""What the first trial with a real reply model found (PL82), and the trial itself.

The first tests replay what llama3.2 was seen to write, with a fake model, and fail without the fix. The last
one asks the real model and runs only where it is installed (marker: integration).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.local import context, llm_adapter
from app.local.config import Config
from app.local.tool_graphs.web_search import NOTHING
from app.local.tools import web_search
from app.local.turns import client_sessions as cs
from app.local.voice import delegate_lane as dl
from app.local.voice.adapters.gate_policy import CorePolicyGate
from app.local.voice.adapters.store_postgres import PostgresSessionStore
from app.local.voice.host import StreamClock, VoiceConfig, VoiceHost
from tests.test_client_turns import engine, model, rows, running, said, say  # noqa: F401 - fixtures
from tests.voice.unit.fakes import fake_ports

FRANCE = "What is the capital of France?"


def replies(model, *texts: str) -> None:  # noqa: F811
    """What the model writes to each request, in order."""
    left, real = list(texts), model.stream

    async def stream(user_text, **kw):
        model.reply = [left.pop(0)] if left else []
        async for token in real(user_text, **kw):
            yield token

    llm_adapter.stream_reply = stream       # the fixture's monkeypatch puts the real one back


# ── a plain fact in the marker ───────────────────────────────────────────────


@pytest.mark.parametrize("wrote", [
    "[DELEGATE: Paris]", f"[DELEGATE: {FRANCE}]", "[DELEGATE: The capital of France is Paris.]",
    "DELEGATE: Paris", "[DELEGATE: Paris", "[DELEGATE: ]", "[thinking]", "",
])
async def test_a_question_the_model_does_not_answer_is_asked_once_more(running, model, caplog, wrote):  # noqa: F811
    _app, http = running
    first = await say(http, "Hey Vox, how are you?")
    await say(http, "My favourite colour is teal.", first["sessionId"])
    replies(model, wrote, "Paris.")
    with caplog.at_level(logging.INFO):
        answer = await say(http, FRANCE, first["sessionId"])
    assert (said(answer), answer["route"]) == ("Paris.", "llm")
    assert len(model.asked) == 4
    assert dl.DELEGATE_MARKER_OPEN in model.asked[2]["system"]
    assert dl.DELEGATE_MARKER_OPEN not in model.asked[3]["system"]      # not told of the helper again
    logged = [r.getMessage() for r in caplog.records]
    [why] = [m for m in logged if "nothing to say cause=" in m]        # which rule left nothing
    cause = ("model_silent" if not wrote else "register:stage_direction" if wrote == "[thinking]"
             else "marker")
    assert f"cause={cause} asking_again=True" in why
    assert not any("Paris" in m or "France" in m for m in logged)


@pytest.mark.parametrize("question", ["How much does a litre of petrol cost now?",
                                      "Who is the prime minister of Canada?"])
async def test_a_question_about_today_is_still_handed_on(running, model, monkeypatch, question):  # noqa: F811
    async def nothing_found(_query):
        return "[web_search: no results]"

    monkeypatch.setattr(web_search, "search", nothing_found)
    _app, http = running
    assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
    replies(model, f"[DELEGATE: {question}]")
    answer = await say(http, question)
    assert (said(answer), answer["route"]) == (f"{dl.DELEGATING_PHRASE} {NOTHING}", "delegate")
    assert model.asked[0]["text"] == question


async def test_a_model_that_stays_silent_is_asked_twice_and_no_more(running, model):  # noqa: F811
    _app, http = running
    replies(model, "", "")
    answer = await say(http, FRANCE)
    assert [s["category"] for s in answer["sentences"]] == ["no_reply"]
    assert len(model.asked) == 2


async def test_a_slow_silent_model_is_not_waited_for_twice(running, model, monkeypatch):  # noqa: F811
    from app.local.turns import router

    _app, http = running
    monkeypatch.setattr(router, "ASK_AGAIN_WITHIN_S", 0.0)
    replies(model, "", "Paris.")
    assert [s["category"] for s in (await say(http, FRANCE))["sentences"]] == ["no_reply"]
    assert len(model.asked) == 1


# ── the latency row on a machine that has been up for weeks ──────────────────

UP_35_DAYS_S = 35 * 24 * 3600.0


async def test_a_turns_times_are_kept_however_long_the_machine_has_been_up(running, model,  # noqa: F811
                                                                           monkeypatch):
    app, http = running
    now = cs.time.monotonic
    monkeypatch.setattr(cs.client_sessions(app), "_now", lambda: UP_35_DAYS_S + now())
    model.first_token_s = 0.05
    await say(http, "how are you")
    [(end, sent, token)] = await rows(app, "SELECT turn_end_ms, llm_request_sent_ms,"
                                           " llm_first_token_ms FROM latency_ledger")
    assert end == sent and 50 <= token - end < 5000
    assert await rows(app, "SELECT ended_at IS NOT NULL FROM turns") == [(True,)]
    assert await rows(app, "SELECT played_at IS NOT NULL FROM replies") == [(True,)]


async def test_the_voice_hosts_times_are_kept_too(running):  # noqa: F811
    app, _http = running
    store, clock = PostgresSessionStore(app), StreamClock(mono=lambda: int(UP_35_DAYS_S * 1000) + 7)
    host = VoiceHost(VoiceConfig(), ports=fake_ports(store=store, gate=CorePolicyGate(), clock=clock))
    session = await store.create_session(0.9, detector="fake")
    await host.reply_turn(session, 1, "how are you", turn_end_ms=clock.mono_ms())
    assert len(await rows(app, "SELECT 1 FROM latency_ledger")) == 1


async def test_a_latency_row_that_fails_loses_nothing_else(running):  # noqa: F811
    app, http = running
    async with app.state.store.pool.connection() as conn:
        await conn.execute("DROP TABLE latency_ledger")
    await say(http, "how are you")
    assert await rows(app, "SELECT ended_at IS NOT NULL FROM turns") == [(True,)]


# ── the machine's own time zone ──────────────────────────────────────────────


@pytest.fixture
def in_toronto(monkeypatch):
    monkeypatch.setenv("TZ", "America/Toronto")


async def test_the_time_is_the_machines_own(running, in_toronto):  # noqa: F811
    _app, http = running
    heard = said(await say(http, "what time is it"))
    here = datetime.now(ZoneInfo("America/Toronto"))
    assert heard.endswith(f" {here.strftime('%Z')}.") and "UTC" not in heard


def test_every_date_the_model_is_given_is_in_that_zone(in_toronto):
    assert context.device_zone(Config()) == "America/Toronto"
    assert "(America/Toronto)" in context.current_context_header(Config())


def test_a_configured_zone_wins(in_toronto):
    from app.local import pre_router

    paris = Config(vox_timezone="Europe/Paris")
    assert context.device_zone(paris) == "Europe/Paris"
    assert pre_router.route("what time is it", paris)[1].split()[-1] in ("CET.", "CEST.")


# ── the reply model is ready before the first words ──────────────────────────


async def test_the_model_is_warmed_at_the_start_with_the_real_instructions(running, model):  # noqa: F811
    app, http = running
    sessions = cs.client_sessions(app)
    sessions.stay_warm()
    await asyncio.sleep(0.05)
    [warm] = model.asked
    assert (warm["text"], warm["note"]) == ("hi", "")
    # A tenant's own assistant name is read after the first turn, not before it is answered.
    assert (await http.patch("/v1/assistant/profile", json={"name": "Aria"})).status_code == 200
    first = await say(http, "how are you")
    await sessions.settle()
    assert [a["text"] for a in model.asked] == ["hi", "how are you", "hi"]
    assert model.asked[1]["system"] == model.asked[2]["system"]         # what the reply will carry
    await say(http, "and now", first["sessionId"])
    await sessions.settle()
    assert len(model.asked) == 4                                        # and only once


async def test_nothing_is_warmed_while_a_turn_is_answered(running, model):  # noqa: F811
    app, http = running
    sessions = cs.client_sessions(app)
    model.reply, model.hold = ["One.", "Two."], asyncio.Event()
    turn = asyncio.create_task(say(http, "tell me two things"))
    while not model.asked:
        await asyncio.sleep(0.01)
    sessions.stay_warm()
    await asyncio.sleep(0.05)
    assert [a["text"] for a in model.asked] == ["tell me two things"]
    model.hold.set()
    await turn


# ── the trial itself ─────────────────────────────────────────────────────────

FACTS = (
    ("How many days are in a leap year?", "366"), ("What is the largest ocean?", "pacific"),
    ("Which planet is closest to the sun?", "mercury"), ("What is the capital of Japan?", "tokyo"),
    ("Who wrote Romeo and Juliet?", "shakespeare"), ("What do bees make?", "honey"),
    ("What is the capital of Canada?", "ottawa"), ("Who painted the Mona Lisa?", "vinci"),
    ("What is frozen water called?", "ice"), ("Which animal is the tallest?", "giraffe"),
    ("How many legs does a spider have?", "eight|8"), ("What is the capital of Italy?", "rome"),
    ("What is the tallest mountain in the world?", "everest"), ("What is the capital of Egypt?", "cairo"),
    ("What do you call a baby kangaroo?", "joey"), ("Who invented the telephone?", "bell"),
    ("What is the chemical symbol for gold?", "au"), ("What is a group of lions called?", "pride"),
    ("How many letters are in the alphabet?", "26"), ("What is the opposite of north?", "south"),
    ("How do you say hello in Spanish?", "hola"), ("What do caterpillars turn into?", "butterfl"),
    ("Which country has the pyramids of Giza?", "egypt"), ("What instrument has 88 keys?", "piano"),
    ("What language do people speak in Brazil?", "portuguese"), ("How many sides does a hexagon have?", "six|6"),
    ("What is the fastest land animal?", "cheetah"), ("What is the hardest natural substance?", "diamond"),
    ("What metal is liquid at room temperature?", "mercury"), ("Why is the sky blue?", "light"),
)


def _model_installed() -> bool:
    try:
        tags = httpx.get(f"{Config().ollama_host}/api/tags", timeout=1).json()
    except (httpx.HTTPError, ValueError):
        return False
    return any(m["name"].startswith(Config().voice_reply_model) for m in tags.get("models", []))


@pytest.mark.integration
@pytest.mark.skipif(not _model_installed(), reason="the reply model is not installed here")
async def test_plain_facts_are_answered_later_in_a_conversation(throwaway_schema, capsys):
    async with engine(throwaway_schema) as (_app, http):
        lost, wrong = [], []
        for question, fact in ((FRANCE, "paris"),) * 10 + FACTS:
            first = await say(http, "Hey Vox, how are you?")
            await say(http, "My favourite colour is teal.", first["sessionId"])
            answer = await say(http, question, first["sessionId"])
            if any(s["category"] != "ok" for s in answer["sentences"]) or answer["route"] != "llm":
                lost.append(question)
            elif not any(word in said(answer).lower() for word in fact.split("|")):
                wrong.append(question)
    with capsys.disabled():
        print(f"\n{10 + len(FACTS)} plain facts at turn 3: {len(lost)} not answered,"
              f" {len(wrong)} answered without the expected word: {wrong}")
    assert lost == []
