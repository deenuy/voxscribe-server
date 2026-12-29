"""Keeping the reply model ready is no reply to a person: nothing gives way to it (VOX-WRK-002, VOX-AGT-004 item 5)."""
from __future__ import annotations

from types import SimpleNamespace

from app.local.config import Config
from app.local.voice.replying import for_nobody, reply_in_progress, while_replying
from tests.testdb import TEST_DATABASE_URL

APP = SimpleNamespace(state=SimpleNamespace())


@while_replying
async def words():
    yield "one"
    yield "two"


async def test_only_a_reply_for_a_person_counts():
    async for _ in words():
        assert reply_in_progress(APP)
    with for_nobody():
        async for _ in words():
            assert not reply_in_progress(APP)
            break
    assert not reply_in_progress(APP)


async def test_the_warm_up_of_the_reply_model_says_so(monkeypatch):
    from app.local import llm_adapter
    from app.local.voice.adapters.delegate_ollama import OllamaDelegate
    seen = []

    @while_replying
    async def reply(*_a, **_k):
        seen.append(reply_in_progress(APP))
        yield "hi"
    monkeypatch.setattr(llm_adapter, "stream_reply", reply)
    delegate = OllamaDelegate(SimpleNamespace(state=SimpleNamespace(settings=Config(database_url=TEST_DATABASE_URL, providers="fake"))))
    await delegate.warm()
    assert seen == [False]
