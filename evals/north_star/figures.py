"""The numbers of a run: which cases are asked, one score, and whether a change is more than chance. Pure.

The score that is compared from run to run comes from the fixed cases alone. Those that are drawn anew each time are shown beside it: with other questions a
score moves by itself. What is not built counts as wrong, so the score climbs when it is; what cannot be measured here is counted apart and never as right.
"""
from __future__ import annotations

import hashlib
import random
from collections.abc import Mapping, Sequence

CORE, ROTATING, HELD, EVERY = "core", "rotating", "held_out", "every"
FIRST = {"briefing", "memory", "priorities", "calendar", "tasks", "conversation", "projects", "personalization"}      # weigh half as much again
CANNOT = ("mail", "sound", "live_web", "health")
RESAMPLES = 1_000


def seed_of(*parts: str) -> str:
    return hashlib.sha256(":".join(parts).encode()).hexdigest()[:8]


def drawn(cases: Sequence[Mapping], seed: str, *, held_out: bool = False) -> list[Mapping]:
    """The fixed ones, those of safety, and one of each area by lot. The same seed draws the same. The held-out ones only when they are asked for."""
    pick, out = random.Random(seed), [c for c in cases if c["tier"] in (CORE, EVERY) or (held_out and c["tier"] == HELD)]
    for area in sorted({c["area"] for c in cases}):
        if pool := sorted((c for c in cases if c["tier"] == ROTATING and c["area"] == area), key=lambda c: c["id"]):
            out.append(pick.choice(pool))
    return out


def unmeasured(case: Mapping) -> str | None:
    """Why it cannot be asked here, or None."""
    if blocked := [u for u in case.get("uses", ()) if u in CANNOT]:
        return f"needs {', '.join(blocked)}"
    return "Vox has to begin it by itself" if case.get("channel") == "event" and case.get("built", True) else None


def of_case(answers: Sequence[Mapping]) -> float:
    """0 to 1 over the answers to one case. What code finds wrong is wrong; a judge only takes away from what code let through, and only when it may."""
    points = [0.0 if a["wrong"] else 1.0 if a.get("judged") is None else a["judged"] for a in answers]
    return sum(points) / len(points) if points else 0.0


def score(by_case: Mapping[str, float], cases: Mapping[str, Mapping], tiers: Sequence[str] = (CORE, EVERY)) -> float | None:
    """0 to 100 over the cases of these tiers, the first areas weighing more."""
    rows = [(1.5 if cases[c]["area"] in FIRST else 1.0, s) for c, s in by_case.items() if cases[c]["tier"] in tiers]
    return round(100 * sum(w * s for w, s in rows) / sum(w for w, _ in rows), 1) if rows else None


def change(now: Mapping[str, float], before: Mapping[str, float], cases: Mapping[str, Mapping]) -> dict | None:
    """The change over the fixed cases that both runs have, in points of 100, with the range in which 95 of 100 draws of the same cases lie."""
    both = [100 * (now[c] - before[c]) for c in now if c in before and cases[c]["tier"] in (CORE, EVERY)]
    if len(both) < 5:
        return None
    pick = random.Random(7)
    means = sorted(sum(pick.choice(both) for _ in both) / len(both) for _ in range(RESAMPLES))
    low, high = means[int(RESAMPLES * .025)], means[int(RESAMPLES * .975) - 1]
    return {"points": round(sum(both) / len(both), 1), "low": round(low, 1), "high": round(high, 1), "cases": len(both), "worse": high < 0, "better": low > 0}


def kappa(model: Sequence[int], person: Sequence[int], *, lowest: int = 1, highest: int = 5) -> float | None:
    """How far a judge agrees with a person beyond chance, with far apart weighing more (quadratic weights). 1 is always, 0 is chance."""
    if len(model) != len(person) or not model:
        return None
    n, size = len(model), highest - lowest + 1
    seen = [[0.0] * size for _ in range(size)]
    for a, b in zip(model, person, strict=True):
        seen[a - lowest][b - lowest] += 1 / n
    rows, columns = [sum(r) for r in seen], [sum(r[k] for r in seen) for k in range(size)]
    far = [[(i - k) ** 2 for k in range(size)] for i in range(size)]
    by_chance = sum(far[i][k] * rows[i] * columns[k] for i in range(size) for k in range(size))
    return None if by_chance == 0 else round(1 - sum(far[i][k] * seen[i][k] for i in range(size) for k in range(size)) / by_chance, 3)


def next_to_fix(by_case: Mapping[str, float], cases: Mapping[str, Mapping], why: Mapping[str, Sequence[str]], most: int = 3) -> list[dict]:
    """Where the most points are to be won: an area, what goes wrong in it, and how much it weighs."""
    lost: dict[tuple[str, str], list[str]] = {}
    for c, s in by_case.items():
        if s < 1:
            for reason in why.get(c) or ["judge"]:
                lost.setdefault((cases[c]["area"], reason), []).append(c)
    rows = [{"area": area, "reason": reason, "cases": sorted(ids), "weight": round(sum((1.5 if area in FIRST else 1.0) * (1 - by_case[c]) for c in ids), 2)} for (area, reason), ids in lost.items()]
    return sorted(rows, key=lambda x: (-x["weight"], x["area"], x["reason"]))[:most]
