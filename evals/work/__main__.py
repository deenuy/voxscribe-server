"""Do real work for invented people, and measure what comes out.

    uv run python -m evals.work --person data-leader [--all-the-way] [--judge gemma4:12b] [--out folder]
    uv run python -m evals.work --pages folder           measure pages that were stored before
    uv run python -m evals.work --evidence               whether statements on something else are told from evidence (evidence.json), in two minutes

Each runs the real graphs in this process, with the models and the web that the engine uses, on a schema of its own in the development database, which is
dropped after. It takes ten minutes for ideas and twenty for the whole way. It ends with 0 when every bar in evals/thresholds.json is met, and 1 otherwise.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import sys
import time
import uuid
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from app.local.agents.models import LocalModel
from app.local.ask.work import evidence, quality, research
from app.local.ask.work import store as s
from app.local.ask.work.lane import begin
from app.local.config import Config
from app.local.migrations import run_migrations
from evals.work import judge

HERE = Path(__file__).parent
BARS = json.loads((HERE.parent / "thresholds.json").read_text())["work"]
WAYS = {"ideas": 10, "all": 20}


@contextlib.asynccontextmanager
async def engine(settings: Config):
    from app.local.app import create_app

    schema = f"eval_{uuid.uuid4().hex[:12]}"
    async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        await conn.execute(f"CREATE SCHEMA {schema}")
    try:
        await run_migrations(settings.database_url, schema=schema)
        models, settings.providers = settings.providers, "fake"         # started without its own models and microphone
        app = await create_app(settings=settings, auth_disabled=True, schema=schema)
        async with app.router.lifespan_context(app):
            app.state.settings.providers = "local" if models == "fake" else models
            async with app.state.store.pool.connection() as conn:
                await conn.execute("INSERT INTO settings (key, value) VALUES ('privacyMode', %s) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (Jsonb("connectors"),))
                await conn.commit()
            yield app
    finally:
        async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
            await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


async def finished(store: s.Store, work: str) -> s.Work:
    while (w := await store.get(work)).state in s.OPEN:
        await asyncio.sleep(1)
    if w.state in (s.FAILED, s.STOPPED):
        raise SystemExit(f"the work ended as {w.state}: {w.reason}")
    return w


async def go(app, person: dict, *, whole: bool) -> tuple[list[dict], dict[str, float]]:
    store, thread, times, began = s.Store.for_app(app), str(uuid.uuid4()), {}, time.monotonic()
    _, work = await begin(app, None, person["asks"], person["said"], thread, str(uuid.uuid4()))
    await finished(store, work)
    times["ideas"] = (time.monotonic() - began) / 60
    if whole:
        await begin(app, {"resume": work, "answer": {"pick": 0}}, "", "", thread, str(uuid.uuid4()))
        await finished(store, work)
        times["all"] = (time.monotonic() - began) / 60
    return [await store.page(c["id"]) for c in reversed(await store.pages())], times


def fits(person: dict, pages: list[dict]) -> float:
    """The share of ideas in the person's own field, by words that were written down beforehand."""
    ideas = [i for p in pages if p["kind"] == "ideas" for i in p["data"]["ideas"]]
    def of(i: dict) -> bool:
        words = " ".join(str(i[k]) for k in ("line", "problem", "why_you", "market")).casefold()
        return any(re.search(rf"\b{re.escape(w)}", words) for w in person["must"]) and not any(w in words for w in person["never"])
    return round(sum(map(of, ideas)) / len(ideas), 3) if ideas else 0.0


async def judged(settings: Config, model: str, person: dict, pages: list[dict]) -> dict[str, dict]:
    out, local = {}, LocalModel(settings)
    for p in pages:
        if p["kind"] in judge.RUBRICS:
            said = await local.complete(model, judge.messages(p, person["asks"], person["said"]), max_tokens=400, timeout_s=400, form=judge.form(p["kind"]))
            out[p["kind"]] = json.loads(said.text)
    return out


class _Desk:
    """As much of a desk as one step needs that only asks the model."""

    offline = False

    def __init__(self, settings: Config) -> None:
        self.made, self._local, self._model = {}, LocalModel(settings), settings.ask_model or settings.llm_model

    async def fill(self, _name: str, told: str, asked: str, form: dict, *, most: int) -> dict:
        said = await self._local.complete(self._model, [{"role": "system", "content": told}, {"role": "user", "content": asked}], max_tokens=most, timeout_s=300, form=form)
        return json.loads(said.text)


async def evidence_told(settings: Config) -> bool:
    right, all_, let_in = 0, 0, []
    for case in json.loads((HERE / "evidence.json").read_text())["cases"]:
        rows = [{"name": "", **r} for r in case["rows"]]
        kept = await research._on_the_subject(_Desk(settings), case, evidence.requirements(evidence.INVESTOR), rows)
        for r in rows:
            all_ += 1
            right += (r in kept) is r["belongs"]
            if (r in kept) is not r["belongs"]:
                print(f"  {'let in  ' if r in kept else 'left out'}  {r['text'][:110]}")
            let_in += [r["text"]] if r in kept and not r["belongs"] else []
    passed = right / all_ >= BARS["evidence_told"] and len(let_in) <= BARS["evidence_let_in"]
    print(f"  {right} of {all_} told right, {len(let_in)} let in that say nothing on the product\n{'PASSED' if passed else 'NOT PASSED'}")
    return passed


def tell(pages: list[dict], times: dict[str, float], person: dict | None, points: dict[str, dict]) -> bool:
    found = quality.measure(pages)
    missed = quality.missed(found, {k: v for k, v in BARS.items() if isinstance(v, float)})
    for name, (value, why) in found.items():
        print(f"  {value:6.1%}  {name}{'   ' + why[0] if why else ''}")
    if person is not None:
        share = fits(person, pages)
        print(f"  {share:6.1%}  fits_the_person")
        missed += [f"fits_the_person: {share:.0%}, the bar is {BARS['fits_the_person']:.0%}"] if share < BARS["fits_the_person"] else []
    for way, minutes in times.items():
        print(f"  {minutes:5.1f} minutes for {way}")
        missed += [f"{way}: {minutes:.0f} minutes, the bar is {BARS['minutes'][way]}"] if minutes > BARS["minutes"][way] else []
    for kind, p in points.items():
        numbers = [v for v in p.values() if isinstance(v, int)]
        print(f"  {sum(numbers) / len(numbers):5.1f} of 5, {kind}, by the judge: {p['why']}")
    print("PASSED" if not missed else "NOT PASSED\n  " + "\n  ".join(missed))
    return not missed


async def main() -> int:
    ask = argparse.ArgumentParser(prog="python -m evals.work", description=__doc__.splitlines()[0])
    ask.add_argument("--person", default="data-leader")
    ask.add_argument("--all-the-way", action="store_true")
    ask.add_argument("--judge", default="", help="a second model of the local server; its points are shown and stop nothing")
    ask.add_argument("--out", type=Path)
    ask.add_argument("--pages", type=Path)
    ask.add_argument("--evidence", action="store_true")
    given = ask.parse_args()
    if given.evidence:
        return 0 if await evidence_told(Config.from_env()) else 1
    if given.pages:
        return 0 if tell([json.loads(f.read_text()) for f in sorted(given.pages.glob("*.json"))], {}, None, {}) else 1
    person = next(c for c in json.loads((HERE / "profiles.json").read_text())["cases"] if c["id"] == given.person)
    settings = Config.from_env()
    print(f"{person['id']}, with {settings.ask_model or settings.llm_model}")
    async with engine(settings) as app:
        pages, times = await go(app, person, whole=given.all_the_way)
        points = await judged(app.state.settings, given.judge, person, pages) if given.judge else {}
    if given.out:
        given.out.mkdir(parents=True, exist_ok=True)
        for p in pages:
            (given.out / f"{person['id']}-{p['kind']}.json").write_text(json.dumps(p, default=str, indent=1))
    return 0 if tell(pages, times, person, points) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
