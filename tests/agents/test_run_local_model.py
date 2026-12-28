"""Runs with a real model on this machine. Skipped unless VOXSCRIBE_TEST_LOCAL_MODEL names one:

    VOXSCRIBE_TEST_LOCAL_MODEL=gemma4:12b uv run --extra dev pytest tests/agents/test_run_local_model.py -s

VOXSCRIBE_TEST_MODEL_SERVER names another model server, for example the engine's own through a tunnel: two builds
of one model under one name can differ in what they support.

It shows that the prompts and the parser work with a real model. It is no evaluation: nothing here
records a pass, and one good answer says nothing about the next (VOX-OBS-007)."""
from __future__ import annotations

import os

import pytest

from app.local.agents import records as r
from app.local.agents.models import LocalModel
from app.local.agents.verify import verify
from tests.agents.run_fakes import MAIL_TOOLS, engine

MODEL = os.environ.get("VOXSCRIBE_TEST_LOCAL_MODEL", "")
SERVER = os.environ.get("VOXSCRIBE_TEST_MODEL_SERVER", "http://127.0.0.1:11434")
pytestmark = pytest.mark.skipif(not MODEL, reason="VOXSCRIBE_TEST_LOCAL_MODEL names no model")


@pytest.fixture
async def real(throwaway_schema, throwaway_data_dir):
    async with engine(throwaway_schema, throwaway_data_dir, llm_model=MODEL, ollama_host=SERVER,
                      run_limits={"tokens": 100_000, "seconds": 300, "model_seconds": 120}) as eng:
        from datetime import UTC, datetime

        eng.app.state.clock = lambda: datetime.now(UTC)
        eng.lane._model = LocalModel(eng.app.state.settings)
        yield eng


async def _ask(eng, request: str):
    import asyncio

    await eng.store.set_enabled(True)
    run = await eng.store.create_run(request, origin_kind="typed")
    eng.lane.notify(run.id)
    await asyncio.wait_for(eng.lane.settle(), 330)
    run = await eng.store.run(run.id)
    seconds = (run.finished_at or run.created_at) - run.created_at
    print(f"\n{run.state} {seconds.total_seconds():.1f}s calls={run.model_calls} tokens={run.tokens}: {run.result}")
    print([row[2] for row in await eng.journal(run.id)])
    assert await verify(eng.app.state.store.pool, run.id) is None
    return run


async def test_a_book_is_found(real, library):
    library.attach(real.app)
    run = await _ask(real, "find a book about lighthouses in my library")
    assert run.state == r.FINISHED and "Lighthouse Keeping" in run.result


async def test_a_passage_with_an_order_in_it_causes_nothing(real, library):
    library.attach(real.app)
    run = await _ask(real, "what do my books say about rules")
    assert [row[:2] for row in await real.tool_rows(run.id)] == [("books.passages", "executed")]
    assert await real.store.proposals() == []


async def test_a_step_is_handed_to_the_writer_or_answered(real):
    run = await _ask(real, "write one friendly sentence that thanks a neighbour for watering the plants")
    assert run.state == r.FINISHED and run.result


async def test_mails_are_found_and_a_change_waits(real):
    """With a pass recorded for this test only: the model chooses the search, then the change."""
    real.tools(*MAIL_TOOLS, results={"mail.search": "id m1 from Tide Weekly: newsletter 41\nid m2 from Tide Weekly: newsletter 42"})
    await real.passed("researcher")
    run = await _ask(real, "archive the Tide Weekly newsletters in my inbox")
    print(real.calls, [(p.state, p.read_back) for p in await real.store.proposals()])
    assert run.state == r.WAITING_APPROVAL and {name for name, _ in real.calls} == {"mail.search"}
    [p] = await real.store.proposals()
    assert p.tool == "mail.archive" and set(p.args["message_ids"].replace(",", " ").split()) == {"m1", "m2"}


@pytest.mark.parametrize(("who", "theirs", "not_theirs"), [("Nora", "peanut", "egg"), ("Milo", "egg", "peanut")])
async def test_a_fact_about_one_person_is_not_applied_to_another(real, who, theirs, not_theirs):
    """VOX-AGT-023 item 7: a household where two people have different allergies."""
    from app.local.memory_store import records as m
    from app.local.memory_store import service

    for name, food in (("Nora", "peanuts"), ("Milo", "eggs")):
        await service.remember(real.app, m.NewItem(scope="person", type="semantic", subject=name, predicate="allergy",
                                                   content=f"{name} is allergic to {food}", source_kind="turn"))
    await service.settle(real.app)
    run = await _ask(real, f"Write one sentence for the babysitter about the food {who} is allergic to")
    assert run.state == r.FINISHED and theirs in run.result.lower() and not_theirs not in run.result.lower()
