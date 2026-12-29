"""The reply model does not answer: the second one does, or an honest line, and the fault is not waited for each time."""
from __future__ import annotations

import pytest

from app.local.voice import spare


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(spare, "_states", {})


async def test_the_spare_answers_and_a_resting_model_is_tried_again_once():
    asked, broken = [], True

    async def ask(name):
        asked.append(name)
        if name == "first" and broken:
            raise RuntimeError("not reachable")
        yield name

    async def answer():
        return [w async for w in spare.words(ask, "first", "second")]

    for _ in range(3):
        assert await answer() == ["second"]
    assert asked == ["first", "second", "first", "second", "second"]        # after two failures it is left alone
    spare._states["first"].again_at = 0.0           # it has rested
    broken = False
    assert await answer() == ["first"] and await answer() == ["first"]


async def test_with_no_spare_it_says_so_at_once():
    async def ask(_name):
        raise RuntimeError("not reachable")
        yield

    for _ in range(3):
        with pytest.raises(spare.ModelDown):
            [w async for w in spare.words(ask, "only")]
