"""The calls of a model for Ask: a shape with one repair, words as they come, a time limit, and nothing off this machine."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import time

import httpx
import pytest

from app.local.agents.models import ModelFailed
from app.local.ask import models as asking
from app.local.config import Config
from app.local.usage import meter
from app.local.voice import replying


class Keeper:
    def __init__(self):
        self.rows = []

    def price(self, **_):
        from app.local.usage.rates import Price
        return Price(0, None, None)

    def add(self, row):
        self.rows.append(row)

    def erased_since(self, *_):
        return False


@pytest.fixture
def keeper(monkeypatch):
    kept = Keeper()
    monkeypatch.setattr(meter, "_keeper", kept)
    return kept


def made(answer, **settings) -> tuple[asking.Models, list[dict]]:
    """Models whose server is `answer(body)`: text, a list of words, or a response."""
    sent: list[dict] = []

    async def serve(request):
        body = json.loads(request.content)
        sent.append(body)
        said = answer(body)
        if asyncio.iscoroutine(said):
            said = await said
        if isinstance(said, httpx.Response):
            return said
        if body["stream"]:
            lines = [{"message": {"content": w}} for w in said] + [{"done": True, "prompt_eval_count": 40, "eval_count": 6}]
            return httpx.Response(200, content="\n".join(map(json.dumps, lines)))
        return httpx.Response(200, json={"message": {"content": said}, "prompt_eval_count": 40, "eval_count": 6})

    app = type("App", (), {"state": type("State", (), {})()})()
    app.state.settings = Config(providers="local", **settings)
    models = asking.Models(app)
    models.transport = models._local.transport = httpx.MockTransport(serve)
    return models, sent


async def test_a_step_asks_for_lines_and_is_counted(keeper):
    models, sent = made(lambda _b: "1 yes")
    assert await models.ask("verify", f"Rules.{asking.TASK}Claims.", passages="[1] A bell.", timeout_s=5, most=40) == "1 yes"
    assert "format" not in sent[0] and sent[0]["options"]["num_predict"] == 40 and [(r.feature, r.status, r.tokens_in) for r in keeper.rows] == [("ask", "ok", 40)]


async def test_every_step_with_passages_begins_the_same(keeper):
    """The model server keeps what it has read for as long as the beginning is the same."""
    models, sent = made(lambda b: ["x"] if b["stream"] else "x")
    _ = [w async for w in models.stream("write", f"Write.{asking.TASK}Q", passages="[1] A bell.", timeout_s=5)]
    for step in ("reflect", "verify", "suggest"):
        await models.ask(step, f"{step}.{asking.TASK}Q", passages="[1] A bell.", timeout_s=5)
    begins = {(b["messages"][0]["content"], b["messages"][1]["content"].split("Task:")[0], b["options"]["num_ctx"]) for b in sent}
    assert len(sent) == 4 and len(begins) == 1 and "[1] A bell." in next(iter(begins))[1]


async def test_words_come_as_they_are_written_and_are_counted(keeper):
    models, sent = made(lambda _b: ["The ", "bell."])
    assert [w async for w in models.stream("write", f"Rules.{asking.TASK}Data.", timeout_s=5)] == ["The ", "bell."]
    assert sent[0]["model"] == "gemma4:12b" and [(r.feature, r.status, r.tokens_out) for r in keeper.rows] == [("ask", "ok", 6)]


async def test_another_model_may_check_than_the_one_that_writes():
    models, sent = made(lambda b: ["x"] if b["stream"] else "1 yes", ask_model="writer:7b", ask_check_model="checker:7b")
    _ = [w async for w in models.stream("write", "r", timeout_s=5)]
    await models.ask("verify", "r", timeout_s=5)
    assert [b["model"] for b in sent] == ["writer:7b", "checker:7b"]


async def test_a_slow_model_ends_with_its_time(keeper):
    async def never(_body):
        await asyncio.sleep(30)
    began = time.monotonic()
    models, _ = made(lambda b: never(b))
    with pytest.raises(ModelFailed, match="timed_out"):
        await models.ask("suggest", "r", timeout_s=0.2)
    with pytest.raises(ModelFailed, match="timed_out"):
        _ = [w async for w in models.stream("write", "r", timeout_s=0.2)]
    assert time.monotonic() - began < 3


@pytest.mark.parametrize("settings, code", [({"ask_model": "big:cloud"}, "not_local"), ({"ollama_host": "http://models.example.com"}, "not_local"), ({"ask_model": "llama3.2"}, "reserved_for_voice")])
async def test_what_is_kept_goes_to_no_other_machine_and_not_to_the_voices_model(settings, code):
    models, sent = made(lambda _b: ["x"], **settings)
    with pytest.raises(ModelFailed, match=code):
        _ = [w async for w in models.stream("write", "r", timeout_s=5)]
    with pytest.raises(ModelFailed, match=code):
        await models.ask("suggest", "r", timeout_s=5)
    assert sent == []


async def test_a_person_who_is_talking_goes_first(monkeypatch):
    models, sent = made(lambda _b: "NONE")
    monkeypatch.setattr(replying, "_POLL_S", 0.02)
    with replying.replying():
        waiting = asyncio.create_task(models.ask("suggest", "r", timeout_s=5))
        await asyncio.sleep(0.2)
        assert sent == []
    await waiting
    assert len(sent) == 1


async def test_nobody_talking_costs_nothing_and_a_suggestion_does_not_wait(monkeypatch):
    monkeypatch.setattr(replying, "_heard_at", None)
    models, sent = made(lambda _b: "NONE")
    began = time.monotonic()
    await models.ask("suggest", "r", timeout_s=5)
    assert time.monotonic() - began < 0.5 and len(sent) == 1
    with replying.replying(), pytest.raises(ModelFailed, match="busy"):
        await models.ask("suggest", "r", timeout_s=5, patient=False)
    assert len(sent) == 1


async def test_a_server_that_does_not_answer_or_refuses():
    def gone(_body):
        raise httpx.ConnectError("no")
    models, _ = made(gone)
    with pytest.raises(ModelFailed, match="unreachable"):
        _ = [w async for w in models.stream("write", "r", timeout_s=5)]
    models, _ = made(lambda _b: httpx.Response(500, text="a secret"))
    with pytest.raises(ModelFailed, match="status_500"):
        _ = [w async for w in models.stream("write", "r", timeout_s=5)]


def test_the_two_settings(monkeypatch, tmp_path):
    env = tmp_path / "env"
    env.write_text("VOXSCRIBE_ASK_MODEL=a:1\nVOXSCRIBE_ASK_CHECK_MODEL=b:2\n")
    for name in ("VOXSCRIBE_ASK_MODEL", "VOXSCRIBE_ASK_CHECK_MODEL"):
        monkeypatch.delenv(name, raising=False)
    found = Config.from_env(str(env))
    assert (found.ask_model, found.ask_check_model) == ("a:1", "b:2") and dataclasses.fields(Config)
    monkeypatch.setenv("VOXSCRIBE_ASK_MODEL", "llama3.2")
    monkeypatch.setenv("VOXSCRIBE_PROVIDERS", "local")
    with pytest.raises(SystemExit):
        Config.from_env(str(env))
