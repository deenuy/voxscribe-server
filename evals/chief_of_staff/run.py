"""How good are the brief, the promise rules and the retrieval of remembered facts, on an invented week.

    uv run python -m evals.chief_of_staff.run                    the rules alone: no database, no model
    uv run python -m evals.chief_of_staff.run --memory URL       also retrieval, in a throwaway schema of a
                                                                 test database, with the local embedding model

Prints figures as JSON and leaves with 1 when a bar of VOX-AGT-015 item 12 or VOX-AGT-016 item 14 is not
met. `--misses` names what was wrong; the week is invented, so nothing private is shown.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.local.chief_of_staff import brief, sources, triage, words
from app.local.chief_of_staff.commitments import I_OWE, OPEN, WAITING, Commitment
from app.local.chief_of_staff.context import Person, WorkingContext

WEEK = json.loads((Path(__file__).parent / "week.json").read_text())
TZ = ZoneInfo("America/Toronto")
BARS = {"top_three_precision": 0.9, "commitments_recorded": 0.9, "false_commitments": 0, "facts_in_first_five": 0.9}


def _facts(day: dict) -> brief.Facts:
    today = date.fromisoformat(day["date"])
    now = datetime.combine(today, time.fromisoformat(day["time"]), TZ)

    def commitment(row) -> Commitment:
        ref, direction, what, person, due_in, age = row
        return Commitment(ref, direction, what, person, None if due_in is None else today + timedelta(days=due_in),
                          OPEN if direction == I_OWE else WAITING, "turn", None, now - timedelta(days=age), None, None)

    def event(row) -> triage.Event:
        start = datetime.combine(today, time.fromisoformat(row[2]), TZ)
        return triage.Event(row[0], row[1], start, start + timedelta(minutes=row[3]))

    calendar = sources.Reading(sources.FAILED) if day.get("calendar") == "failed" \
        else sources.Reading(sources.OK, tuple(map(event, day["events"])))
    mail = tuple(triage.Mail(ref, sender, subject, now - timedelta(hours=2), **more) for ref, sender, subject, more in day["mail"])
    given = WEEK["context"]
    return brief.Facts(
        now=now, tz=TZ, commitments=[commitment(c) for c in day["commitments"]],
        context=WorkingContext(tuple(given["priorities"]), tuple(Person(*p) for p in given["people"]), tuple(given["noise"])),
        readings=sources.Readings(calendar, sources.Reading(sources.OK, mail), sources.Reading(sources.OK)),
        approvals=[SimpleNamespace(id=ref, read_back=text) for ref, text in day.get("approvals", ())],
        runs=[SimpleNamespace(id=ref, request=text, state="failed", error_code="timeout", finished_at=now)
              for ref, text in day.get("failed_runs", ())])


def score_briefs(misses: list[str]) -> dict:
    right = shown = found = wanted = kept_out = planted = longest = 0
    for day in WEEK["days"]:
        body, spoken = brief.day(_facts(day), lambda _text: True)
        top = [x["ref"] for x in body["lines"] if x["aloud"]][:3]
        everywhere = {x["ref"] for x in body["lines"]}
        shown, right = shown + len(top), right + sum(ref in day["acceptable"] for ref in top)
        wanted, found = wanted + len(day["must"]), found + sum(ref in top for ref in day["must"])
        out = [*day["omitted"], *day.get("never_top", ())]
        planted += len(out)
        kept_out += sum(ref not in everywhere for ref in day["omitted"]) + sum(ref not in top for ref in day.get("never_top", ()))
        longest = max(longest, len(spoken.split()))
        if day.get("says", spoken) not in spoken:
            misses.append(f"{day['name']}: said {spoken!r}")
        if set(top) - set(day["acceptable"]) or set(day["must"]) - set(top) or everywhere & set(day["omitted"]):
            misses.append(f"{day['name']}: top {top}")
    return {"top_three_precision": round(right / shown, 3), "top_three_right": f"{right} of {shown}",
            "must_have_in_top_three": f"{found} of {wanted}", "kept_out": f"{kept_out} of {planted}", "longest_spoken_words": longest}


def score_promises(misses: list[str]) -> dict:
    now, out = datetime(2027, 3, 1, 7, 0, tzinfo=TZ), {}
    for split in ("dev", "held_out"):
        made = got = false = negatives = 0
        for ref, _, text, expected in (s for s in WEEK["sentences"] if s[1] == split):
            negatives += expected is None
            p = words.promise(text, now=now, tz=TZ)
            found = p and {"direction": p.direction, "person": p.person, "due": p.due_on.isoformat() if p.due_on else None}
            made += expected is not None
            if expected is None:
                false += p is not None
                right = p is None
            else:
                right = p is not None and all(found[k] == v for k, v in expected.items()) \
                    and ("due" in expected or p.due_on is None or "next week" in text)
                got += right
                false += p is not None and p.direction != expected["direction"]
            if not right:
                misses.append(f"{ref} {split}: {text!r} gave {p}")
        out[split] = {"commitments_recorded": round(got / made, 3), "recorded": f"{got} of {made}",
                      "false_commitments": false, "false": f"{false} of {negatives}"}
    return out


async def score_memory(url: str, misses: list[str]) -> dict:
    """How often the fact that answers the question is among the first five recalled, by meaning and by
    words alone. Without the embedding model the first figure is null."""
    import psycopg

    from app.local.config import Config
    from app.local.memory_store import records as r
    from app.local.memory_store import service
    from app.local.memory_store.store import MemoryStore
    from app.local.migrations import run_migrations
    from app.local.providers import select_providers
    from app.local.store import Store

    schema, facts = f"t_{uuid.uuid4().hex[:8]}", WEEK["memory"]["facts"]
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(f"CREATE SCHEMA {schema}")
    try:
        await run_migrations(url, schema=schema)
        store = await Store.create(url, schema=schema, enforced=False)
        app = SimpleNamespace(state=SimpleNamespace(store=store, providers=select_providers("local", Config(database_url=url))))
        memory, reader = MemoryStore(store.pool), r.Reader(agent="coordinator")
        for n, fact in enumerate(facts):
            await memory.write(r.NewItem(scope="person", type="semantic", content=fact, source_kind="turn", subject="note",
                                         predicate=str(n)), flagged=False)
        embedded = await service.embed_pending(app)
        out: dict = {}
        for way in ("by_meaning", "by_words"):
            hits = 0
            for question, answer in WEEK["memory"]["questions"]:
                vector = await service._embedded_question(app, question) if way == "by_meaning" and embedded == len(facts) else {}
                first = [i.content for i in (await memory.recall(reader, question, **vector)).trusted[:5]]
                hits += facts[answer] in first
                if way == "by_meaning" and facts[answer] not in first:
                    misses.append(f"memory: {question!r} did not recall {facts[answer]!r}")
            out[way] = round(hits / len(WEEK["memory"]["questions"]), 3)
            out[f"{way}_count"] = f"{hits} of {len(WEEK['memory']['questions'])}"
        if embedded != len(facts):
            out["by_meaning"] = None
        await store.close()
        return {"facts_in_first_five": out, "facts": len(facts), "embedding_model": app.state.providers["embedding_provider"].name}
    finally:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            await conn.execute(f"DROP SCHEMA {schema} CASCADE")


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("--memory", metavar="URL", help="a test database for the retrieval figures")
    ask.add_argument("--misses", action="store_true")
    given, misses = ask.parse_args(), []
    result = {"brief": score_briefs(misses), "promises": score_promises(misses), "at": datetime.now(UTC).date().isoformat()}
    if given.memory:
        result["memory"] = asyncio.run(score_memory(given.memory, misses))
    held = result["promises"]["held_out"]
    met = {"top_three_precision": result["brief"]["top_three_precision"] >= BARS["top_three_precision"],
           "commitments_recorded": held["commitments_recorded"] >= BARS["commitments_recorded"],
           "false_commitments": held["false_commitments"] == BARS["false_commitments"]}
    if given.memory:
        met["facts_in_first_five"] = (result["memory"]["facts_in_first_five"]["by_meaning"] or 0) >= BARS["facts_in_first_five"]
    print(json.dumps({**result, "bars_met": met}, indent=2))
    if given.misses:
        print("\n".join(misses), file=sys.stderr)
    return 0 if all(met.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
