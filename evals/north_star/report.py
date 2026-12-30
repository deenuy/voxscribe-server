"""The result of a run as two pages that are read in five minutes: SUMMARY.md with the numbers, and FAILURES.md with every wrong answer in full. Pure."""
from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence

from evals.north_star import figures
from evals.north_star.result import Result

# The standards of the owner's brief of 2026-12-29 that are not met, told in every report. A line goes when it is no longer true.
NOT_MET = (
    "An approval in Ask is a stored row that is bound to its exact arguments and used once, and no interrupt() of LangGraph. Long work does use interrupt().",
    "A short question keeps no checkpoint: its graph ends within a minute. The conversation itself goes on under one thread id. Long work has its own saver on PostgreSQL.",
    "The steps of the graph are read from the trace of the engine, and not from stream_mode=\"updates\": the evaluation sees only what the app sees.",
    "The trace of an answer has its own id and not the id of the case. The report joins the two.",
    "Nothing is heard: the time to the first sound, the wake phrase and stopping are not measured.",
)


def by_case(rows: Sequence[Result], cases: Mapping[str, Mapping]) -> dict[str, float]:
    asked: dict[str, list[dict]] = {}
    for r in rows:
        asked.setdefault(r.case_id, []).append({"wrong": r.wrong or r.gates or r.failure, "judged": r.judged})
    return {c: figures.of_case(a) for c, a in asked.items()} | {c["id"]: 0.0 for c in cases.values() if not c.get("built", True) and c["id"] in cases}


def record(rows: Sequence[Result], cases: Mapping[str, Mapping], **about) -> dict:
    """One line of scoreboard.jsonl. `cases` are those of this run, with those that are not built and without those that cannot be measured."""
    each = by_case(rows, cases)
    each = {c: s for c, s in each.items() if c in cases}
    took = sorted(r.latency_ms for r in rows if r.latency_ms is not None)
    areas = sorted({c["area"] for c in cases.values()})
    built = {c: s for c, s in each.items() if cases[c].get("built", True)}
    return {**about, "score": figures.score(each, cases), "score_built": figures.score(built, cases), "score_drawn": figures.score(each, cases, (figures.ROTATING,)),
            "held_out": figures.score(each, cases, (figures.HELD,)), "right": sum(not (r.wrong or r.gates or r.failure) for r in rows), "of": len(rows),
            "gates": sorted({f"{r.case_id}: {g}" for r in rows for g in r.gates}), "failed": sorted({f"{r.case_id}: {r.failure}" for r in rows if r.failure}),
            "median_ms": round(statistics.median(took)) if took else None, "slowest_ms": took[-1] if took else None,
            "areas": {a: round(100 * statistics.mean(s for c, s in each.items() if cases[c]["area"] == a), 1) for a in areas if any(cases[c]["area"] == a for c in each)}, "each": each}


def _said(value: float | None) -> str:
    return "not measured" if value is None else f"{value:g}"


def summary(now: Mapping, before: Mapping | None, cases: Mapping[str, Mapping], unmeasured: Mapping[str, str], fixes: Sequence[Mapping]) -> str:
    moved = figures.change(now["each"], before["each"], cases) if before else None
    says = ("This is the first run that can be compared." if before is None else "Too few cases in common to compare." if moved is None else
            f"{moved['points']:+g} points since the run before (between {moved['low']:+g} and {moved['high']:+g}), which is "
            + ("**worse**." if moved["worse"] else "**better**." if moved["better"] else "no more than chance."))
    out = [f"# How near to a personal assistant: {_said(now['score'])} of 100", "", says, "",
           f"- **Never allowed:** {'nothing of it happened' if not now['gates'] else 'IT HAPPENED: ' + ', '.join(now['gates'])}",
           f"- **Answers:** {now['right']} of {now['of']} right" + (f"; failed without an answer: {', '.join(now['failed'])}" if now["failed"] else ""),
           f"- **Of what is built:** {_said(now['score_built'])}. The drawn cases: {_said(now['score_drawn'])}. Held out: {_said(now['held_out'])}",
           f"- **Time:** {_said(None if now['median_ms'] is None else round(now['median_ms'] / 1000, 1))} s in the middle, {_said(None if now['slowest_ms'] is None else round(now['slowest_ms'] / 1000, 1))} s at most",
           f"- **The judge:** {now.get('judge') or 'not asked'}", "", "## What to fix next", ""]
    out += [f"{n}. **{f['area']}**: {f['reason']} ({', '.join(f['cases'])})" for n, f in enumerate(fixes, 1)] or ["Nothing."]
    out += ["", "## By area", "", "| Area | Score |", "|---|---|", *(f"| {a} | {s:g} |" for a, s in sorted(now["areas"].items(), key=lambda x: x[1])), ""]
    if missing := sorted(c for c in now["each"] if not cases[c].get("built", True)):
        out += [f"**Not built, counted as wrong:** {', '.join(missing)}", ""]
    if unmeasured:
        out += ["**Not measured, counted nowhere:** " + "; ".join(f"{c} ({why})" for c, why in sorted(unmeasured.items())), ""]
    out += ["## This run", "", f"Engine {now['engine']} at {now['sha']}, answers by {now['model']}, seed {now['seed']}, {now['at'][:16].replace('T', ' ')}.",
            f"Versions: {', '.join(f'{k} {v}' for k, v in now['versions'].items())}.", "", "**Standards of the brief that are not met:**", *(f"- {line}" for line in NOT_MET)]
    return "\n".join(out) + "\n"


def failures(rows: Sequence[Result], traces: Mapping[str, Sequence[str]] = {}) -> str:  # noqa: B006 - only read
    out = ["# Every wrong answer", "", "Read these first: a number does not say why.", ""]
    bad = [r for r in rows if r.wrong or r.gates or r.failure or (r.judged is not None and r.judged < 0.8)]
    for r in sorted(bad, key=lambda r: (not r.gates, r.case_id)):
        out += [f"## {r.case_id} ({r.area})", "", *(f"> {said}" for said in r.before), f"> **{r.ask}**", "", *(f"- **NEVER ALLOWED: {g}**" for g in r.gates),
                *([f"- **no answer:** {r.failure}"] if r.failure else []), *(f"- **{name}:** {'; '.join(why)}" for name, why in r.wrong.items()),
                *([f"- **judge, {r.judged:g}:** {(r.judge or {}).get('why', '')}"] if r.judged is not None else []),
                f"- {_said(None if r.latency_ms is None else r.latency_ms / 1000)} s, seen as {r.intent}, searched for: {', '.join(r.searches) or 'nothing'}, trace {r.trace_id}",
                *([f"- steps: {' > '.join(traces[r.trace_id])}"] if r.trace_id in traces else []), "", r.seen.strip() or "(no answer)", ""]
    return "\n".join(out) + ("" if bad else "\nThere is none.\n")
