"""Do work as a skill says, for an invented request, and measure the pages.

    uv run python -m evals.skills --say "/Company research Bookhound" [--out folder]
    uv run python -m evals.skills --pages folder        measure pages that were stored before

The real graph, with the models and the web that the engine uses, on a schema of its own in the development database, which is dropped after. Nothing of the person is
read. It ends with 0 when every bar of evals/thresholds.json for work is met.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import uuid
from pathlib import Path

from app.local.ask.skills.find import find
from app.local.ask.skills.store import Skills
from app.local.ask.work import quality
from app.local.ask.work import store as s
from app.local.ask.work.lane import begin_skill
from app.local.config import Config
from evals.work.__main__ import BARS, engine, finished

SAMPLE = "/Startup PRD and UX prototype a tool that compares two versions of a data warehouse before a migration goes live and shows which numbers changed, for data engineers in mid-sized retailers"


def unknown(pages: list[dict]) -> tuple[int, int]:
    """(parts that say that nothing was found, cells of tables that say unknown)"""
    all_ = [x for p in pages for x in p["blocks"]]
    return sum(x["type"] == "note" and x["tone"] == "warn" for x in all_), sum(c.strip().casefold().startswith("unknown") for x in all_ if x["type"] == "table" for r in x["rows"] for c in r)


def tell(pages: list[dict]) -> bool:
    found = quality.measure(pages)
    for name, (value, why) in found.items():
        print(f"  {value:6.1%}  {name}{'   ' + '; '.join(why[:3]) if why else ''}")
    missed, (parts, cells) = quality.missed(found, {k: v for k, v in BARS.items() if isinstance(v, float)}), unknown(pages)
    print(f"  {parts} parts and {cells} cells say that nothing was found\n{'PASSED' if not missed else 'NOT PASSED: ' + '; '.join(missed)}")
    return not missed


async def main() -> int:
    ask = argparse.ArgumentParser(prog="python -m evals.skills", description=__doc__.splitlines()[0])
    ask.add_argument("--say", default=SAMPLE)
    ask.add_argument("--out", type=Path)
    ask.add_argument("--pages", type=Path)
    ask.add_argument("--found", action="store_true", help="print what was found, each with its page")
    given = ask.parse_args()
    if given.pages:
        return 0 if tell([json.loads(f.read_text()) for f in sorted(given.pages.glob("*.json"))]) else 1
    async with engine(Config.from_env()) as app:
        kept = await Skills.for_app(app).all()
        if (found := find(given.say, [k.skill for k in kept])) is None or not found.on:
            raise SystemExit("no skill answers to that, or it does not say what to work on")
        began, store = time.monotonic(), s.Store.for_app(app)
        text = next(k.text for k in kept if k.skill.name == found.skill.name)
        _, work = await begin_skill(app, found.skill, text, found.on, "", str(uuid.uuid4()), str(uuid.uuid4()))
        w = await finished(store, work)
        pages = [await store.page(c["id"]) for c in reversed(await store.pages())]
    print(f"{found.skill.title}: {(time.monotonic() - began) / 60:.1f} minutes")
    for step in sorted((x for x in w.steps if x["ms"]), key=lambda x: -x["ms"])[:6]:
        print(f"  {step['ms'] / 1000:5.0f} s  {step['text']}")
    if given.found:
        by_number = {x["n"]: x for x in pages[0]["data"]["sources"]}
        for c in pages[0]["data"]["claims"].values():
            print(f"  {c['type']:17} {c['text'][:170]} ({', '.join(by_number[r]['site'] for r in c['refs'])})")
    if given.out:
        given.out.mkdir(parents=True, exist_ok=True)
        for p in pages:
            (given.out / f"{re.sub(r'[^a-z0-9]+', '-', p['kind'])}.json").write_text(json.dumps(p, default=str, indent=1))
    return 0 if tell(pages) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
