"""How the newest answer was written: samples that are bounded, times that were measured, and nothing made up."""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from app.local import events, llm_adapter, tenancy
from app.local.usage import answers, meter
from app.local.usage.answers import MOST_SAMPLES, Answer, Answers, Pace
from app.local.usage.features import doing
from tests.test_client_turns import say
from tests.usage.conftest import MARKER, Pretend
from tests.usage.test_ledger import through

LAST = {"done": True, "prompt_eval_count": 812, "eval_count": 84, "eval_duration": 2_000_000_000, "load_duration": 40_000_000}
WORDS = [{"message": {"content": word}} for word in ("The ", f"{MARKER} ", "is ", "well.")]
ACTIVITY = "/v1/runtime/activity"


def speeds(pace: Pace) -> list[float]:
    return [round((p2 - p1) / (t2 - t1) * 1000) for (t1, p1), (t2, p2) in zip(pace.samples, pace.samples[1:], strict=False)]


# ── the samples ──────────────────────────────────────────────────────────────


def test_each_piece_is_a_sample_with_its_own_time():
    pace = Pace()
    for ms in (300, 325, 350, 400):
        pace.piece(ms)
    assert pace.samples == [(300, 1), (325, 2), (350, 3), (400, 4)] and speeds(pace) == [40, 40, 20]


def test_pieces_that_come_at_once_are_one_sample():
    pace = Pace()
    for ms in (300, 325, 350, 1350, 1351, 1352, 1353):      # the reader was held up for a second
        pace.piece(ms)
    assert pace.samples[-1] == (1353, 7) and speeds(pace)[-1] == 4     # the average over the wait, not a jump


@pytest.mark.parametrize("pieces", [MOST_SAMPLES, MOST_SAMPLES + 1, 5_000, 100_000])
def test_samples_are_bounded_and_the_speed_stays_right(pieces):
    pace = Pace()
    for n in range(pieces):
        pace.piece(300 + n * 25)                             # 40 a second, however long it goes on
    assert MOST_SAMPLES / 2 <= len(pace.samples) <= MOST_SAMPLES and pace.pieces == pieces
    assert set(speeds(pace)) == {40}
    assert pace.samples == sorted(pace.samples) and pace.samples[0] == (300, 1)


# ── one for each person ──────────────────────────────────────────────────────


def ended(state="done", first=300) -> Answer:
    return Answer("m", state=state, first_token_ms=first)


def test_an_answer_begun_on_a_guess_and_given_up_leaves_the_one_before():
    kept, real, guess = Answers(), ended(), ended("stopped", None)
    kept.begin("ann", real), kept.end("ann", real)
    kept.begin("ann", guess)
    assert kept.newest("ann") is guess
    kept.end("ann", guess)
    assert kept.newest("ann") is real and kept.newest("bob") is None


def test_one_that_failed_or_was_stopped_half_way_is_the_newest():
    kept = Answers()
    for answer in (ended(), ended("failed", None), ended("stopped")):
        kept.begin(None, answer), kept.end(None, answer)
        assert kept.newest(None) is answer


def test_people_are_bounded_and_what_was_forgotten_does_not_come_back():
    kept = Answers()
    for n in range(Answers.MOST + 5):
        answer = ended()
        kept.begin(str(n), answer), kept.end(str(n), answer)
    assert kept.newest("4") is None and kept.newest("5") is not None
    under_way = ended()
    kept.begin("9", under_way)
    kept.forget("9")
    kept.end("9", under_way)
    assert kept.newest("9") is None


# ── measured on the reply's own path ─────────────────────────────────────────


async def test_a_reply_says_how_it_was_written_and_holds_no_word(running, server):
    app, http = running
    server.lines = [*WORDS, LAST]
    assert (await http.get(ACTIVITY)).json() == {"reply": None, "test": None}
    await say(http, f"tell me about {MARKER}")
    res = await http.get(ACTIVITY)
    reply = res.json()["reply"]
    assert (reply["state"], reply["model"], reply["modelName"], reply["errorCode"]) == ("done", "llama3.2", "Llama 3.2", None)
    assert (reply["tokens"], reply["tokensPerSecond"], reply["loadMs"], reply["coldStart"]) == (84, 42.0, 40, False)
    assert 0 <= reply["firstTokenMs"] < 5000 and reply["samples"][-1]["pieces"] == 4
    assert MARKER not in res.text and "well" not in res.text


async def test_the_first_token_is_the_one_in_the_trace(running, server):
    from app.local.observability import spans
    from app.local.observability import store as traces

    app, http = running
    turn = (await say(http, "how are you"))["turnId"]
    await app.state.tracer.flush()
    [step] = [s for s in await traces.trace(app.state.store.pool, spans.trace_id(turn)) if s.kind == "model_call"]
    assert step.attributes["first_token_ms"] == (await http.get(ACTIVITY)).json()["reply"]["firstTokenMs"]


async def test_a_cold_start_is_told_from_what_the_model_server_measured(app, server):
    server.lines = [*WORDS, {**LAST, "load_duration": 4_200_000_000}]
    answer = Answer("m")
    [_ async for _ in llm_adapter.stream_reply("hi", answer=answer)]
    assert answer.cold_start is True and answer.load_ms == 4200


@pytest.mark.parametrize("last", [
    {"done": True}, {"done": True, "eval_count": 84}, {"done": True, "eval_duration": 5}, {"done": True, "eval_count": True, "eval_duration": "2"}])
async def test_what_the_server_does_not_say_stays_unknown(app, server, last):
    server.lines = [*WORDS, last]
    answer = Answer("m")
    [_ async for _ in llm_adapter.stream_reply("hi", answer=answer)]
    assert answer.state == "done" and answer.first_token_ms is not None
    assert (answer.tokens_per_second, answer.load_ms, answer.cold_start) == (None, None, None)


async def test_a_reply_that_is_stopped_has_no_speed_but_keeps_what_was_seen(app, server):
    server.lines = [*WORDS, LAST]
    words = llm_adapter.stream_reply("hi")
    await anext(words)
    assert app.state.usage.answers.newest(None).state == "writing"
    await words.aclose()
    seen = app.state.usage.answers.newest(None)
    assert (seen.state, seen.tokens, seen.tokens_per_second) == ("stopped", None, None) and seen.first_token_ms is not None


async def test_a_reply_that_fails_says_so_with_a_code(app, server):
    server.status = 500
    with pytest.raises(RuntimeError):
        [_ async for _ in llm_adapter.stream_reply(MARKER)]
    seen = app.state.usage.answers.newest(None)
    assert (seen.state, seen.error_code, seen.first_token_ms) == ("failed", "status_500", None)


async def test_keeping_the_model_warm_and_other_work_are_no_reply(app, server):
    with doing("warm_up"):
        [_ async for _ in llm_adapter.stream_reply("hi")]
    through()[1].complete("s", "p")
    assert app.state.usage.answers.newest(None) is None


async def test_who_looks_hears_when_it_begins_writes_and_ends(app, server):
    async with events.subscribe() as heard:
        [_ async for _ in llm_adapter.stream_reply(MARKER)]
        told = [heard.get_nowait() for _ in range(heard.qsize())]
    assert [e["data"]["state"] for e in told if e["type"] == "runtime.activity"] == ["waiting", "writing", "done"]
    assert MARKER not in json.dumps(told)


async def test_a_reply_does_not_fail_because_nobody_could_be_told(app, server, monkeypatch):
    monkeypatch.setattr(events, "publish", lambda *_a, **_k: 1 / 0)
    assert [_ async for _ in llm_adapter.stream_reply("hi")]


async def test_erase_forgets_it_also_when_it_is_under_way(running, server):
    app, http = running
    words = llm_adapter.stream_reply("hi")
    await anext(words)
    assert (await http.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    await words.aclose()
    assert (await http.get(ACTIVITY)).json()["reply"] is None


async def test_each_person_sees_only_their_own(tenant_engine, server):
    http, _app, as_user = tenant_engine
    ann, bob = as_user("pace-ann"), as_user("pace-bob")
    with tenancy.tenant_scope(tenancy.tenant_key("pace-ann")):
        [_ async for _ in llm_adapter.stream_reply("hi")]
    assert (await http.get(ACTIVITY, headers=ann)).json()["reply"]["state"] == "done"
    assert (await http.get(ACTIVITY, headers=bob)).json()["reply"] is None
    for path in ("", "/activity"):
        assert (await http.get(f"/v1/runtime{path}")).status_code == 401


# ── who is waited for ────────────────────────────────────────────────────────


async def test_a_model_is_waited_for_until_its_first_word_on_any_thread():
    go, asked = threading.Event(), threading.Event()

    class Slow(Pretend):
        def stream(self, *_args):
            asked.set()
            go.wait(5)
            yield "a"

    model = meter.metered({"llm": Slow()})["llm"]
    work = asyncio.create_task(asyncio.to_thread(model.complete, "s", "p"))
    await asyncio.to_thread(asked.wait, 5)
    assert meter.waited_for() == {"gemma4:e4b"}
    go.set()
    await work
    assert meter.waited_for() == set()


def test_a_call_that_fails_is_not_waited_for_any_more():
    with pytest.raises(RuntimeError):
        through(RuntimeError("no"))[1].complete("s", "p")
    assert meter.waited_for() == set()
    assert "warm_up" not in answers.FEATURES and "speed_test" not in answers.FEATURES
