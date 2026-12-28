"""The memory suite is well formed and fails in both directions. The embedding model is asked by the suite itself."""
import json

from app.local.memory_store import when
from evals.memory import __main__ as suite


def test_the_cases_are_enough_and_well_formed():
    data = suite.cases()
    asked = {half: {c["ask"] for c in data[half]} for half in ("tune", "held_out")}
    assert not asked["tune"] & asked["held_out"]
    for half in asked:
        needing = [c for c in data[half] if c["needs"]]
        assert len(needing) >= 20 and len(data[half]) - len(needing) >= 20
        assert all(set(c["needs"]) <= set(data["items"]) for c in needing)
        assert all(when.decide(c["ask"]).look for c in needing)         # a rule never skips what needs memory


def test_giving_everything_or_nothing_misses_the_thresholds():
    data, limits = suite.cases(), json.loads(suite.THRESHOLDS.read_text())["memory"]
    for given in (list, lambda _needs: list(data["items"])):
        assert suite.missed(suite.scores([(c, given([])) for c in data["held_out"]], [0.1]), limits)
    assert suite.missed(suite.scores([(c, c["needs"]) for c in data["held_out"]], [0.1]), limits) == []
    assert suite.missed(suite.scores([(c, c["needs"]) for c in data["held_out"]], [6.0]), limits)
