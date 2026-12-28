"""The role records and the pure rules on runs, the journal and proposals (VOX-AGT-002, 006, 008)."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.local.agents import records as r
from app.local.agents.roles import FIELDS, ROLE_RECORDS, RoleError, load_roles
from app.local.tools.registry import default_registry
from tests.agents.helpers import NOW


def test_the_five_roles_and_their_limits():
    roles = load_roles()
    assert list(roles) == ["coordinator", "researcher", "bookhound", "writer", "reviewer"]
    assert set(roles["coordinator"].hands_to) == set(roles) - {"coordinator"}
    assert all(not roles[n].hands_to for n in roles if n != "coordinator")
    assert all(not roles[n].tools for n in ("coordinator", "writer", "reviewer"))
    assert [n for n in roles if roles[n].may_write_final] == ["coordinator"]


def test_tools_are_named_by_pattern():
    roles = load_roles()
    names = [s.name for s in default_registry().specs()]
    assert {"web.search", "reminder.create"} <= {n for n in names if roles["researcher"].may_use(n)}
    assert roles["researcher"].may_use("mail.archive") and not roles["researcher"].may_use("books.find")
    assert roles["bookhound"].may_use("books.find") and not roles["bookhound"].may_use("web.search")


@pytest.mark.parametrize("missing", FIELDS)
def test_a_role_without_a_field_is_refused_by_name(missing):
    record = {k: v for k, v in ROLE_RECORDS[1].items() if k != missing}
    with pytest.raises(RoleError) as err:
        load_roles([ROLE_RECORDS[0], record])
    assert err.value.field == missing


def test_a_seventh_role_a_repeat_and_an_unknown_target_are_refused():
    extra = [{**ROLE_RECORDS[3], "name": f"extra{n}"} for n in range(2)]
    with pytest.raises(RoleError, match="at most 6"):
        load_roles([*ROLE_RECORDS, *extra])
    with pytest.raises(RoleError, match="twice"):
        load_roles([*ROLE_RECORDS, ROLE_RECORDS[1]])
    with pytest.raises(RoleError, match="hands_to"):
        load_roles([ROLE_RECORDS[0]])


def test_every_allowed_change_of_a_run_and_no_other():
    allowed = {(a, b) for a in r.RUN_STATES for b in r.RUN_STATES if r.can_move(a, b)}
    assert allowed == {
        ("queued", "running"), ("queued", "paused"), ("queued", "failed"), ("queued", "cancelled"),
        ("running", "waiting_approval"), ("running", "paused"), ("running", "finished"), ("running", "failed"),
        ("running", "cancelled"),
        ("waiting_approval", "queued"), ("waiting_approval", "running"), ("waiting_approval", "paused"),
        ("waiting_approval", "failed"), ("waiting_approval", "cancelled"),
        ("paused", "queued"), ("paused", "running"), ("paused", "waiting_approval"), ("paused", "failed"),
        ("paused", "cancelled"),
        ("finished", "delivered"),
    }


def _chain(n: int = 4) -> list[r.JournalRecord]:
    out, prev = [], ""
    for seq in range(1, n + 1):
        out.append(r.link("run-1", seq, r.Step(kind=r.MODEL_CALL, agent="writer", tokens_in=seq), NOW, prev))
        prev = out[-1].digest
    return out


def test_the_chain_finds_an_altered_a_missing_and_a_swapped_record():
    chain = _chain()
    assert r.first_bad_seq(chain) is None
    altered = replace(chain[2], step=replace(chain[2].step, tokens_in=99))
    assert r.first_bad_seq([*chain[:2], altered, chain[3]]) == 3
    resealed = r.link("run-1", 3, altered.step, NOW, chain[1].digest)       # its own digest made right
    assert r.first_bad_seq([*chain[:2], resealed, chain[3]]) == 4
    assert r.first_bad_seq([chain[0], *chain[2:]]) == 2
    assert r.first_bad_seq([chain[1], chain[0]]) == 1
    assert r.first_bad_seq([]) == 1


@pytest.mark.parametrize("field,value", [
    ("outcome", "it went well today"), ("ref_id", "a b"), ("input_digest", "hello"), ("agent", "The Writer"),
    ("model", "a model\nname"), ("tokens_in", "7"), ("duration_ms", -1), ("kind", "note"),
])
def test_a_journal_record_has_no_place_for_text(field, value):
    with pytest.raises(ValueError):
        r.Step(**{"kind": r.STATE, field: value})
