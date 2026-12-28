"""How Ask does with a real model, over an invented town. It says, for each question and in all: whether the reflection
said "enough", how many sentences were backed before and after the cited page was read, calls of the model and seconds.

    VOXSCRIBE_TEST_DATABASE_URL=... python -m evals.ask --models http://127.0.0.1:11434 --model <name> [--out file.json]

It makes a schema of its own in the test database and drops it at the end. The library is the pretend one of the tests;
its passages are cut at CUT characters, so that some sentences rest on what only the whole page says. The figures are
the checking model's own opinion of the writing model's sentences. They are not a proof that an answer is right.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
import uuid

import httpx
import psycopg

from app.local.ask import graph, nodes, offline
from app.local.ask.models import Models
from app.local.migrations import run_migrations
from evals.ask.corpus import BOOKS, DOCUMENTS, QUESTIONS, RECORDINGS
from tests.ask.conftest import document, recording
from tests.connectors.library_service import LibraryService
from tests.test_client_turns import engine
from tests.testdb import TEST_DATABASE_URL, unsafe_reason

COUNTS: list[tuple] = []        # of each call: tokens read, how many of them were still known, tokens written, seconds of writing
CUT = 330
_NUMBER = {title: n for n, title in enumerate(BOOKS, 1)}


def look_up(name: str, args: dict):
    if name == "bookhound_find_documents":
        rows = [t for t in BOOKS if offline.overlap(args["query"], t) > 0]
        return {"documents": [{"document_id": _NUMBER[t], "title": t, "authors": ["A. Writer"], "year": 1999, "doc_type": "book", "page_count": 4, "topics": [], "matched_by": "name"}
                              for t in rows][:args["limit"]], "next_offset": None}
    if name == "bookhound_search_passages":
        rows = sorted(((offline.overlap(args["query"], f"{t} {x}"), t, p, x) for t, ps in BOOKS.items() for p, x in ps.items()), reverse=True)
        return {"next_offset": None, "passages": [{"document_id": _NUMBER[t], "title": t, "page": p, "section": "", "text": x[:CUT], "text_truncated": len(x) > CUT, "words_matched": []}
                                                  for _, t, p, x in rows[:args["limit"]]]}
    title = next((t for t, n in _NUMBER.items() if n == args["document_id"]), None)
    if title is None:
        return "No document with that number is open to this connector"
    about = {"document_id": args["document_id"], "title": title, "page_count": 4}
    if name == "bookhound_get_document":
        return about | {"authors": ["A. Writer"], "year": 1999, "doc_type": "book", "topics": [], "summary": "", "summary_truncated": False, "chapters": []}
    return about | {"pages": [{"page": p, "text": BOOKS[title][p], "text_truncated": False} for p in range(args["start_page"], args["end_page"] + 1) if p in BOOKS[title]]}


class AsTheServerIsSet(httpx.AsyncBaseTransport):
    """Leaves out the size of the context: a model that somebody else is using would be loaded again for another one."""

    async def handle_async_request(self, request):
        body = json.loads(request.content)
        body.get("options", {}).pop("num_ctx", None)
        async with httpx.AsyncHTTPTransport() as real:
            sent = httpx.Request(request.method, request.url, json=body, extensions=request.extensions)
            answer = await real.handle_async_request(sent)
            told = await answer.aread()
            for line in told.splitlines():
                if b'"prompt_eval_count"' in line:
                    said = json.loads(line)
                    COUNTS.append((said["prompt_eval_count"], said.get("prompt_eval_cached_count") or 0, said["eval_count"], round(said["eval_duration"] / 1e9, 1)))
            return httpx.Response(answer.status_code, content=told)


class Timed(Models):
    def __init__(self, app) -> None:
        super().__init__(app)
        self.offline, self.took = False, []
        self.transport = self._local.transport = AsTheServerIsSet()

    async def ask(self, purpose, *args, **kw):
        began = time.monotonic()
        try:
            return await super().ask(purpose, *args, **kw)
        finally:
            self.took.append((purpose, round(time.monotonic() - began, 1)))

    async def stream(self, purpose, *args, **kw):
        began = time.monotonic()
        try:
            async for word in super().stream(purpose, *args, **kw):
                yield word
        finally:
            self.took.append((purpose, round(time.monotonic() - began, 1)))


async def one(app, question: str, missing: int) -> dict:
    models, first = Timed(app), {}
    COUNTS.clear()
    real = nodes._read_what_was_cut

    async def counted(d, s, checked):
        first.update(claims=len(checked), backed=sum(c["ok"] for _, c in checked))
        await real(d, s, checked)
    nodes._read_what_was_cut = counted
    app.state.ask_seen = None           # every question by itself
    delattr(app.state, "ask_seen")
    began = time.monotonic()
    try:
        r = await graph.ask(app, graph.Question(question), models=models)
    except Exception as exc:  # noqa: BLE001 - a failure is a result here
        return {"question": question, "failed": f"{type(exc).__name__}: {exc}", "calls": models.took, "seconds": round(time.monotonic() - began, 1)}
    finally:
        nodes._read_what_was_cut = real
    said = [s["text"] for s in r["steps"] if s["name"] == "reflect"]
    checks = r["checks"]
    return {"question": question, "missing_parts": missing, "answered": checks["answered"], "gaps": r["gaps"], "notices": [n["code"] for n in r["notices"]],
            "reflects": len(said), "enough": sum(t == "Enough to write" for t in said), "unfinished": sum("did not finish" in t for t in said),
            "claims": checks["claims"], "backed": checks.get("supported", 0), "unsure": len(checks.get("unsure", [])), "unsupported": [u["reason"] for u in checks["unsupported"]],
            "first_check": first, "calls": models.took, "tokens": list(COUNTS), "seconds_to_answer": round(r["ms"] / 1000, 1), "seconds": round(time.monotonic() - began, 1), "answer": r["answer"], "steps": [s["text"] for s in r["steps"]]}


def summary(rows: list[dict]) -> dict:
    ok = [r for r in rows if "failed" not in r]
    total = lambda key: sum(r[key] for r in ok)     # noqa: E731
    before = [(r["first_check"]["backed"], r["first_check"]["claims"]) for r in ok if r["first_check"]]
    calls = [s for r in rows for _, s in r["calls"]] or [0]
    return {"questions": len(rows), "failed": len(rows) - len(ok), "answered": total("answered"), "reflections": total("reflects"), "enough": total("enough"),
            "unfinished": total("unfinished"), "claims": total("claims"), "backed": total("backed"), "unsure": total("unsure"),
            "last_check_before_pages": {"backed": sum(b for b, _ in before), "claims": sum(c for _, c in before)},
            "answers_with_a_missing_part_that_name_a_gap": f"{sum(bool(r['gaps']) or not r['answered'] for r in ok if r['missing_parts'])} of {sum(bool(r['missing_parts']) for r in ok)}",
            "answers_without_one_that_name_a_gap": f"{sum(bool(r['gaps']) or not r['answered'] for r in ok if not r['missing_parts'])} of {sum(not r['missing_parts'] for r in ok)}",
            "tokens_a_question": {"read": round(sum(t[0] for r in ok for t in r["tokens"]) / len(ok)), "of_them_known": round(sum(t[1] for r in ok for t in r["tokens"]) / len(ok)), "written": round(sum(t[2] for r in ok for t in r["tokens"]) / len(ok))},
            "calls_a_question": round(len(calls) / len(rows), 1), "seconds_to_answer": {"median": statistics.median(r["seconds_to_answer"] for r in ok), "most": max(r["seconds_to_answer"] for r in ok)},
            "longest_call_s": max(calls)}


async def main() -> None:
    options = argparse.ArgumentParser()
    options.add_argument("--models", required=True)
    options.add_argument("--model", default="")
    options.add_argument("--out")
    options.add_argument("--pick", default="", help="numbers of questions, counted from 1, such as 4,12")
    o = options.parse_args()
    if why := unsafe_reason():
        raise SystemExit(why)
    schema, rows = f"t_{uuid.uuid4().hex[:8]}", []
    async with await psycopg.AsyncConnection.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        await conn.execute(f"CREATE SCHEMA {schema}")
    await run_migrations(TEST_DATABASE_URL, schema=schema)
    try:
        async with engine(schema) as (app, _http):
            with LibraryService() as service:
                service._look_up = look_up
                service.attach(app)
                app.state.settings.ollama_host = o.models
                app.state.settings.ask_model = o.model or app.state.settings.llm_model
                for title, lines in RECORDINGS.items():
                    await recording(app, title, *lines)
                for name, texts in DOCUMENTS.items():
                    await document(app, name, *texts)
                picked = [int(n) - 1 for n in o.pick.split(",") if n] or range(len(QUESTIONS))
                for question, missing in (QUESTIONS[n] for n in picked):
                    async with app.state.store.pool.connection() as conn:       # the day's text is not what is measured
                        await conn.execute("DELETE FROM ask_library_reads")
                    rows.append(await one(app, question, missing))
                    print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
                    if o.out:
                        with open(o.out, "w", encoding="utf-8") as file:
                            json.dump({"model": app.state.settings.ask_model, "summary": summary(rows), "rows": rows}, file, indent=1, ensure_ascii=False)
    finally:
        async with await psycopg.AsyncConnection.connect(TEST_DATABASE_URL, autocommit=True) as conn:
            await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    print(json.dumps(summary(rows), indent=1))


asyncio.run(main())
