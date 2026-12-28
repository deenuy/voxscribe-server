"""Is a remembered thing given when an answer needs it, and never when it does not? (VOX-AGT-023 items 1 and 3)

    uv run python -m evals.memory --database URL              the held-out half, which the thresholds judge
    uv run python -m evals.memory --database URL --tune       the half the limits were chosen on, with every miss

It needs a test database, where it makes a schema and drops it again, and the local embedding model
(its server's address in OLLAMA_HOST, when it is not this machine's). No reply model is asked: this is about what the model is given, not what it says.
Exit code 0 when every threshold is met, 1 otherwise, 2 when it could not be run.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

DATA = Path(__file__).parent / "cases.json"
THRESHOLDS = Path(__file__).parents[1] / "thresholds.json"


def cases() -> dict:
    data = json.loads(DATA.read_text())
    if data.get("synthetic") is not True:
        raise ValueError("a dataset says that it is synthetic")
    return data


def scores(asked: list[tuple[dict, list[str]]], decided_ms: list[float]) -> dict:
    """`asked`: each case with the ids of the items it was given."""
    needing = [(c, got) for c, got in asked if c["needs"]]
    others = [(c, got) for c, got in asked if not c["needs"]]
    return {
        "given_when_needed_percent": round(100 * sum(set(c["needs"]) <= set(got) for c, got in needing) / len(needing), 1),
        "nothing_when_not_needed_percent": round(100 * sum(not got for _, got in others) / len(others), 1),
        "extra_items": sum(len(set(got) - set(c["needs"])) for c, got in needing),
        "decided_ms_at_most": round(max(decided_ms), 3)}


def missed(found: dict, limits: dict) -> list[str]:
    return [f"{name}: {found[name]}, {limit} is needed" for name, limit in limits.items()
            if (found[name] > limit if name.endswith("at_most") else found[name] < limit)]


async def ask(app, data: dict, half: str) -> tuple[list[tuple[dict, list[str]]], list[float]]:
    """Remember the items, then look for each question as a turn does, with the embedding waited for."""
    from app.local.memory_store import recall, service, when
    from app.local.memory_store import records as r
    from app.local.memory_store.store import MemoryStore

    memory = MemoryStore.for_app(app)
    ids = {}
    for name, content in data["items"].items():
        ids[(await memory.write(r.NewItem(scope="person", type="episodic", content=content, source_kind="turn"),
                                flagged=False)).id] = name
    await service.embed_pending(app)
    asked, decided = [], []
    for case in data[half]:
        started = time.perf_counter()
        decision = when.decide(case["ask"])
        decided.append((time.perf_counter() - started) * 1000)
        items = []
        if decision.look:
            words = when.telling(await memory.lexemes(case["ask"]))
            items, _ = await memory.stated_near(case["ask"], words, rule=decision.rule, limit=recall.REPLY_ITEMS,
                                                **await service.embedded_question(app, case["ask"]))
        asked.append((case, [ids[i.id] for i in items]))
    return asked, decided


async def run(url: str, half: str) -> int:
    import psycopg

    from app.local.config import Config
    from app.local.migrations import run_migrations
    from app.local.providers import select_providers
    from app.local.store import Store

    schema = f"t_{uuid.uuid4().hex[:8]}"
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(f"CREATE SCHEMA {schema}")
    store = None
    try:
        await run_migrations(url, schema=schema)
        store = await Store.create(url, schema=schema, enforced=False)
        host = os.environ.get("OLLAMA_HOST", "").strip()
        settings = Config(database_url=url, **({"ollama_host": host} if host else {}))
        app = SimpleNamespace(state=SimpleNamespace(store=store, providers=select_providers("local", settings)))
        data = cases()
        try:
            app.state.providers["embedding_provider"].embed(["warm up"])
        except Exception as exc:  # noqa: BLE001
            print(f"NOT RUN. The embedding model does not answer: {type(exc).__name__}", file=sys.stderr)
            return 2
        asked, decided = await ask(app, data, half)
    finally:
        if store is not None:
            await store.close()
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            await conn.execute(f"DROP SCHEMA {schema} CASCADE")
    found = scores(asked, decided)
    for case, got in asked:
        if set(got) != set(case["needs"]):
            print(f"  needs {', '.join(case['needs']) or 'nothing':<16} given {', '.join(got) or 'nothing':<40} {case['ask']}")
    print("\n" + "\n".join(f"{name:<34}{value}" for name, value in found.items()))
    short = missed(found, json.loads(THRESHOLDS.read_text())["memory"])
    print("PASSED" if not short else "NOT PASSED\n" + "\n".join(f"  - {line}" for line in short))
    return 1 if short else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.memory", description=__doc__.split("\n")[0])
    parser.add_argument("--database", required=True, metavar="URL", help="a test database, never one that holds real data")
    parser.add_argument("--tune", action="store_true", help="the half the limits were chosen on")
    args = parser.parse_args(argv)
    return asyncio.run(run(args.database, "tune" if args.tune else "held_out"))


if __name__ == "__main__":
    sys.exit(main())
