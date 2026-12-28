"""Shared memory against Postgres (migration 032): scope, grants, trust, superseding and the owner's
controls (ADR 0006, VOX-AGT-013, VOX-CTL-005). Synthetic text, the test database only."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

import pytest

from app.local.memory_store import records as r
from app.local.memory_store.store import MemoryStore
from app.local.store import Store
from tests.agents.helpers import MARKER, NOW, Clock
from tests.conftest import _DB_URL

# A question that shares a word with every item these tests write.
EVERY_WORD = ("everyone ann bob conversation mine discovery fact Oslo Bergen note letters city")
RESEARCHER, WRITER = r.Reader("researcher", person="ann", session_id="s1"), r.Reader("writer", person="ann")


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
async def db(throwaway_schema):
    store = await Store.create(_DB_URL, schema=throwaway_schema, enforced=False)
    yield store
    await store.close()


@pytest.fixture
def memory(db, clock):
    return MemoryStore(db.pool, clock=clock)


def new(content="a note", **kw) -> r.NewItem:
    return r.NewItem(**{"scope": "tenant", "type": "episodic", "source_kind": "agent",
                        "written_by": "researcher", "content": content, **kw})


def fact(content, source="turn", **kw) -> r.NewItem:
    return new(content, type="semantic", subject="Home", predicate="city", source_kind=source,
               written_by=None if source == "owner" else "researcher", **kw)


async def _seen(memory, reader) -> set[str]:
    return {i.content for i in (await memory.recall(reader, EVERY_WORD)).trusted}


# ── trust ────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("source,trust", [
    ("owner", "owner_asserted"), ("turn", "user_stated"), ("agent", "agent_inferred"),
    ("mail", "external_untrusted"), ("calendar", "external_untrusted"), ("web", "external_untrusted"),
    ("tool", "external_untrusted"), ("something_new", "external_untrusted"),
])
def test_trust_comes_from_the_kind_of_source_alone(source, trust):
    assert r.trust_for(source) == trust
    assert "trust" not in {f for f in r.NewItem.__dataclass_fields__}


@pytest.mark.parametrize("bad,code", [
    ({"source_kind": "owner"}, "source_mismatch"),                          # a role speaking as the owner
    ({"source_kind": "books"}, "book_text"),
    ({"scope": "agent", "agent": "writer"}, "scope_mismatch"),              # into another role's items
    ({"scope": "session"}, "scope_mismatch"),
    ({"scope": "tenant", "person": "ann"}, "scope_mismatch"),
    ({"type": "semantic"}, "fact_incomplete"),
    ({"content": " "}, "content_length"),
])
def test_an_item_in_the_wrong_place_is_refused(bad, code):
    with pytest.raises(r.MemoryRefused) as err:
        new(**bad)
    assert err.value.code == code


@pytest.mark.parametrize("item,flagged,state", [
    (new(), False, "active"),
    (new(source_kind="mail"), False, "active"),                             # an untrusted episode, labelled
    (new(), True, "quarantined"),
    (fact("Oslo", source="web"), False, "quarantined"),
    (new(type="procedural"), False, "quarantined"),
    (new(type="procedural", source_kind="turn"), False, "quarantined"),
    (new(type="procedural", source_kind="owner", written_by=None), False, "active"),
    (new(type="pinned_profile", source_kind="web"), False, "quarantined"),
])
async def test_what_may_be_used_and_what_waits_for_the_owner(memory, item, flagged, state):
    stored = await memory.write(item, flagged=flagged)
    assert stored.state == state
    found = await memory.recall(RESEARCHER, EVERY_WORD)
    assert (stored.id in {i.id for i in (*found.trusted, *found.untrusted)}) == (state == "active")


# ── superseding ──────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("old,newer,wins", [
    ("agent", "turn", True), ("turn", "owner", True), ("turn", "turn", True), ("owner", "owner", True),
    ("agent", "agent", False), ("turn", "agent", False), ("owner", "turn", False), ("owner", "agent", False),
])
async def test_who_may_supersede_whom(memory, clock, old, newer, wins):
    first = await memory.write(fact("Oslo", source=old), flagged=False)
    clock.forward(days=1)
    second = await memory.write(fact("Bergen", source=newer), flagged=False)
    active = {i.content for i in await memory.items(state="active")}
    if wins:
        assert active == {"Bergen"} and second.supersedes_id == first.id
        (old_version,) = (await memory.earlier_versions([second]))[second.id]
        assert old_version.id == first.id and old_version.valid_to == clock.now
    else:
        assert active == {"Oslo"} and second.state == "conflict" and second.supersedes_id is None


async def test_an_untrusted_source_never_touches_a_stated_fact(memory):
    await memory.write(fact("Oslo"), flagged=False)
    await memory.write(fact("Bergen", source="mail"), flagged=False)
    assert await _seen(memory, RESEARCHER) == {"Oslo"}
    assert [i.content for i in await memory.items(state="quarantined")] == ["Bergen"]


async def test_the_same_words_are_kept_once_and_can_only_gain_trust(memory):
    first = await memory.write(fact("Lives in Oslo", source="agent"), flagged=False)
    assert (await memory.write(fact("lives  in oslo", source="agent"), flagged=False)).id == first.id
    better = await memory.write(fact("Lives in Oslo", source="turn"), flagged=False)
    assert better.supersedes_id == first.id and better.trust == "user_stated"
    assert (await memory.write(fact("Lives in Oslo", source="web"), flagged=True)).id == better.id
    assert len(await memory.items()) == 1


async def test_two_facts_written_at_once_never_are_both_active(memory):
    await asyncio.gather(*(memory.write(fact(f"City {n}", source="agent"), flagged=False) for n in range(6)))
    assert len(await memory.items(state="active")) == 1 and len(await memory.items(state="conflict")) == 5


# ── scope and grants ─────────────────────────────────────────────────────────────────────


async def test_a_role_reads_its_own_scopes_only(memory):
    await memory.write(new("everyone"), flagged=False)
    await memory.write(new("ann's", scope="person", person="ann"), flagged=False)
    await memory.write(new("bob's", scope="person", person="bob"), flagged=False)
    await memory.write(new("this conversation", scope="session", session_id="s1"), flagged=False)
    await memory.write(new("another conversation", scope="session", session_id="s2"), flagged=False)
    await memory.write(new("mine", scope="agent", agent="researcher"), flagged=False)
    assert await _seen(memory, RESEARCHER) == {"everyone", "ann's", "this conversation", "mine"}
    assert await _seen(memory, WRITER) == {"everyone", "ann's"}
    assert await _seen(memory, r.Reader("writer")) == {"everyone"}


async def test_a_grant_shares_until_it_ends(memory, clock):
    await memory.write(new("discovery", scope="agent", agent="researcher"), flagged=False)
    await memory.write(new("a fact", scope="shared", agent="researcher", type="semantic", subject="a",
                           predicate="b"), flagged=False)
    grant = await memory.grant(grantor="coordinator", grantee="writer", agent="researcher",
                               expires_at=NOW + timedelta(hours=1))
    assert await _seen(memory, WRITER) == {"discovery", "a fact"}
    assert await _seen(memory, r.Reader("reviewer")) == set()
    assert await memory.revoke(grant.id) and await _seen(memory, WRITER) == set()
    await memory.grant(grantor="coordinator", grantee="writer", agent="researcher", type="semantic",
                       expires_at=NOW + timedelta(hours=1))
    assert await _seen(memory, WRITER) == {"a fact"}
    clock.forward(hours=1)
    assert await _seen(memory, WRITER) == set()


async def test_only_the_coordinator_grants_and_a_routine_needs_the_owner(memory):
    routine = await memory.write(new("fold the letters", scope="agent", agent="researcher", type="procedural"),
                                 flagged=False)
    await memory.confirm(routine.id)
    soon = NOW + timedelta(hours=1)
    base = {"grantor": "coordinator", "grantee": "writer", "agent": "researcher", "expires_at": soon}
    for bad in ({"grantor": "researcher"}, {"grantee": "nobody"}, {"grantee": "researcher"}, {"expires_at": NOW},
                {"type": "anything"}):
        with pytest.raises(r.MemoryRefused, match="grant_not_allowed"):
            await memory.grant(**{**base, **bad})
    with pytest.raises(r.MemoryRefused, match="owner_approval_needed"):
        await memory.grant(**base, type="procedural")
    await memory.grant(**base)                                  # every type, without the owner
    assert await _seen(memory, WRITER) == set()
    await memory.grant(**base, type="procedural", owner_approved=True)
    assert await _seen(memory, WRITER) == {"fold the letters"}


# ── the owner's controls ─────────────────────────────────────────────────────────────────


async def test_a_correction_is_the_owners_new_version(memory, clock):
    old = await memory.write(fact("Oslo"), flagged=False)
    clock.forward(minutes=1)
    fixed = await memory.correct(old.id, "Bergen")
    assert (fixed.trust, fixed.state, fixed.supersedes_id, fixed.subject) == (
        "owner_asserted", "active", old.id, "home")
    assert await _seen(memory, RESEARCHER) == {"Bergen"}
    with pytest.raises(r.MemoryRefused, match="superseded"):
        await memory.correct(old.id, "Molde")
    with pytest.raises(r.MemoryRefused, match="superseded"):
        await memory.confirm(old.id)


async def test_confirming_accepts_an_item_and_settles_a_conflict(memory, clock):
    await memory.write(fact("Oslo"), flagged=False)
    clock.forward(minutes=1)
    rival = await memory.write(fact("Bergen", source="mail", source_ref="m-1"), flagged=False)
    done = await memory.confirm(rival.id)
    assert (done.state, done.trust, done.source_kind) == ("active", "owner_asserted", "mail")
    assert await _seen(memory, RESEARCHER) == {"Bergen"}
    assert [v.content for v in (await memory.earlier_versions([done]))[done.id]] == ["Oslo"]


async def test_deleting_empties_every_version(memory, db):
    old = await memory.write(fact(f"the {MARKER}", source_ref=MARKER), flagged=False)
    item = await memory.correct(old.id, f"another {MARKER}")
    assert await memory.delete(item.id) and not await memory.delete(item.id)
    assert await memory.items() == [] and await _seen(memory, RESEARCHER) == set()
    async with db.pool.connection() as conn:
        rows = await (await conn.execute("SELECT row_to_json(m)::text FROM memory_items m")).fetchall()
    assert len(rows) == 2 and MARKER not in str(rows)


async def test_search_and_filters(memory):
    await memory.write(new("The boiler was serviced in March"), flagged=False)
    await memory.write(new("The bicycle needs a new chain", source_kind="mail"), flagged=False)
    assert [i.content for i in await memory.items(q="boilers march")] == ["The boiler was serviced in March"]
    assert await memory.items(q="boiler chain") == []
    assert len(await memory.items(trust="external_untrusted")) == 1 and await memory.items(type="semantic") == []


async def test_an_export_holds_items_versions_and_events_and_can_be_one_persons(memory):
    a = await memory.write(new("ann's", scope="person", person="ann"), flagged=False)
    await memory.write(new("bob's", scope="person", person="bob"), flagged=False)
    await memory.correct(a.id, "ann's, corrected")
    everything = await memory.export()
    assert len(everything["items"]) == 3
    assert [e["operation"] for e in everything["events"]] == ["write", "write", "correct", "export"]
    anns = await memory.export("ann")
    assert {i["person"] for i in anns["items"]} == {"ann"} and len(anns["items"]) == 2
    assert [e["operation"] for e in anns["events"]] == ["write", "correct", "export", "export"]


async def test_every_step_leaves_an_event_with_no_word_in_it(memory, db, caplog):
    with caplog.at_level(logging.DEBUG):
        item = await memory.write(fact(MARKER, source="web", source_ref=MARKER), flagged=False)
        await memory.confirm(item.id)
        item = await memory.correct(item.id, f"{MARKER} again")
        grant = await memory.grant(grantor="coordinator", grantee="writer", agent="researcher",
                                   expires_at=NOW + timedelta(hours=1))
        await memory.recall(RESEARCHER, MARKER)
        await memory.items()
        await memory.export()
        await memory.revoke(grant.id)
        await memory.revoke(grant.id)                   # already ended: no second event
        await memory.delete(item.id)
    async with db.pool.connection() as conn:
        rows = await (await conn.execute(
            "SELECT actor, operation, row_to_json(e)::text FROM memory_events e ORDER BY seq")).fetchall()
    assert [(a, o) for a, o, _ in rows] == [
        ("researcher", "write"), ("owner", "confirm"), ("owner", "correct"), ("coordinator", "grant"),
        ("researcher", "read"), ("owner", "read"), ("owner", "export"), ("owner", "revoke"), ("owner", "delete")]
    assert MARKER not in json.dumps([row[2] for row in rows]) and MARKER not in caplog.text
