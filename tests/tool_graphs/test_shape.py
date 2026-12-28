"""What every tool's graph keeps to: its steps, its bounds, and that there is always a sentence."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("langgraph")

from app.local.tool_graphs import shape  # noqa: E402
from app.local.tool_graphs.desk import GRAPHS, Found, ToolDesk  # noqa: E402
from app.local.tools.runtime import CallContext  # noqa: E402

LATE = "That took too long."


def graph(**steps) -> shape.Graph:
    async def on(_talk, follows):
        return follows

    def step(follows):
        return follows if callable(follows) else lambda talk: on(talk, follows)

    usual = {"understand": "do", "ask": "end", "do": "check", "check": "say", "say": "end"}
    return shape.Graph("t", (), lambda _a, _t: {}, lambda _t: True, {n: step(f) for n, f in {**usual, **steps}.items()},
                       LATE, within_s=0.3)


def talk(words="x") -> shape.Talk:
    return shape.Talk(None, CallContext("s", "t"), words)


async def test_the_steps_are_taken_in_order():
    done = await graph().run(talk())
    assert done.path == ["understand", "do", "check", "say"]


async def slow(_talk):
    await asyncio.sleep(5)


async def broken(_talk):
    raise RuntimeError("secret words")


@pytest.mark.parametrize("steps", [
    {"do": slow}, {"do": broken}, {"understand": "say", "say": "do"}, {"check": "do"}], ids=["slow", "broken", "no such edge", "in circles"])
async def test_whatever_goes_wrong_there_is_one_sentence_and_no_word_in_the_log(steps, caplog):
    with caplog.at_level("INFO"):
        done = await graph(**steps).run(talk("my words"))
    assert done.said == [LATE] and not done.waits
    assert "secret" not in caplog.text and "my words" not in caplog.text


async def test_a_question_waits_for_one_answer_only_and_only_in_its_conversation(monkeypatch):
    async def ask(t):
        t.waits, t.said = True, ["Which?"]
        return "end"

    async def understand(t):
        return "do" if t.asked else "ask"

    async def say(t):
        t.said = [f"done {t.words}"]
        return "end"

    one = graph(understand=understand, ask=ask, say=say)
    monkeypatch.setattr("app.local.tool_graphs.desk.find", lambda _a, text: Found(one, {}) if text == "go" else None)
    desk = ToolDesk(None)
    ctx = CallContext("s", "t")
    assert await desk.answer(await desk.find("go", "s"), "go", ctx) == ["Which?"]
    assert await desk.find("that one", "other") is None
    assert await desk.answer(await desk.find("that one", "s"), "that one", ctx) == ["done that one"]
    assert await desk.find("that one", "s") is None
    await desk.answer(await desk.find("go", "s"), "go", ctx)
    desk.session_closed("s")
    assert await desk.find("that one", "s") is None


def test_each_tool_has_a_function_for_every_step_and_no_edge_to_nowhere():
    assert len({g.route for g in GRAPHS}) == len(GRAPHS)
    for g in GRAPHS:
        assert set(g.steps) == set(g.edges), g.route
        assert {n for follows in g.edges.values() for n in follows} <= set(g.steps), g.route
