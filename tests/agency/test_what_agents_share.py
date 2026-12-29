"""What one agent knows of another's work, from the words of the person to a role's prompt. Synthetic text only."""
from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from app.local.memory_store import records as m
from app.local.memory_store import service
from app.local.memory_store.store import MemoryStore
from tests.agents.run_fakes import engine

HAND = {"hand_to": "writer", "task": "write one line about the jobs that suit"}


async def test_a_preference_told_in_a_conversation_reaches_two_roles_after_a_restart(throwaway_schema, throwaway_data_dir):
    pytest.importorskip("langgraph")
    async with engine(throwaway_schema, throwaway_data_dir) as first:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=first.app), base_url="http://test") as http:
            said = await http.post("/v1/voice/turns", json={"text": "Remember that I prefer jobs in lighthouse engineering"})
            assert said.json()["route"] == "remember"
        await service.settle(first.app)
    async with engine(throwaway_schema, throwaway_data_dir) as later:       # another engine, another conversation
        model = later.model(HAND, "Lighthouse jobs suit.", "Lighthouse jobs suit.")
        run = await later.ask("write one line about the jobs that suit me")
        assert run.result == "Lighthouse jobs suit."
        journal = [(kind, agent) for kind, agent, _ in await later.journal(run.id)]
        assert ("memory", "coordinator") in journal and ("memory", "writer") in journal
        assert ["lighthouse engineering" in str(p) for p in model.prompts[:2]] == [True, True]


async def test_a_finding_kept_for_a_run_has_its_author_and_is_shared_only_by_a_grant(eng):
    """The parts exist: attribution, isolation, a grant. Nothing in the product calls them (test_open_questions.py)."""
    eng.model("Done.", "Done.")
    run = await eng.ask("write a line about lamps")
    item = await service.write_from_run(eng.app, run_id=run.id, agent="researcher", source="agent",
                                        content="The brass lamp is the quiet one", source_ref=run.id)
    assert (item.written_by, item.trust, item.source_ref) == ("researcher", m.AGENT_INFERRED, run.id)
    store, writer = MemoryStore.for_app(eng.app), m.Reader("writer")

    async def seen():
        return [i.id for i in (await store.recall(writer, "brass lamp")).trusted]

    assert await seen() == []
    grant = await store.grant(grantor="coordinator", grantee="writer", agent="researcher",
                              expires_at=eng.clock + timedelta(hours=1))
    assert await seen() == [item.id]
    assert await store.revoke(grant.id) and await seen() == []
