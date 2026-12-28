"""The suite that runs before every deployment passes here too, and fails in both directions."""
from types import SimpleNamespace

from app.local.voice.adapters.gate_policy import CorePolicyGate
from evals.claims import __main__ as claims


def test_no_false_claim_passes_and_no_honest_sentence_is_replaced():
    assert [(c["id"], c["text"]) for c in claims.wrong(CorePolicyGate())] == []


def test_a_gate_that_says_yes_or_no_to_everything_fails(monkeypatch, capsys):
    for always in ("pass", "replace"):
        gate = SimpleNamespace(check=lambda *_a, always=always: SimpleNamespace(decision=always))
        monkeypatch.setattr(claims, "CorePolicyGate", lambda gate=gate: gate)
        assert claims.main() == 1
    assert "NOT PASSED" in capsys.readouterr().out


def test_the_cases_have_their_own_ids_and_both_sides():
    every = claims.cases()
    assert len({c["id"] for c in every}) == len(every)
    assert sum(not c["passes"] for c in every) >= 15 and sum(c["passes"] for c in every) >= 50
