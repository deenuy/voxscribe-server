"""An engine with the Quality page switched on, and helpers that write invented Ask questions and model calls straight into
the test database. Every text here is made up: each of the four kinds of text has its own marker, so a test can search each response for the ones that must never leave."""
from __future__ import annotations

import dataclasses
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from tests.test_client_turns import engine

MARKER = "zebraquestion"                    # the question
ANSWER = "zebraanswer"
COMMENT = "zebracomment"
STATEMENT = "zebrastatement"


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as (app, http):
        app.state.settings = dataclasses.replace(app.state.settings, quality_dashboard=True)
        yield app, http


async def do(app, sql: str, *args) -> None:
    async with app.state.store.pool.connection() as conn:
        await conn.execute(sql, args)


async def question(app, *, thread: str | None = None, ago_minutes: int = 5, good: bool | None = None, reasons=(),
                   checks: dict | None = None, answered: bool = True, intent: str = "lookup") -> str:
    """One question of Ask, made up. Returns its identifier."""
    run = str(uuid.uuid4())
    checks = {"answered": True, "claims": 2, "supported": 2, "unsupported": [], "unsure": [], "complete": True} if checks is None else checks
    when = datetime.now(UTC) - timedelta(minutes=ago_minutes)
    await do(app, "INSERT INTO ask_runs (id, thread_id, question, answer, checks, good, reasons, comment, intent, latency_ms,"
                  " created_at, finished_at) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, 1200, %s, %s)",
             run, thread or run, f"{MARKER} the question", f"{ANSWER} the answer" if answered else None, json.dumps(checks), good,
             list(reasons), f"{COMMENT} the comment", intent, when, when if answered else None)
    return run


async def call(app, run: str, *, tokens_in: int, tokens_out: int, estimated: bool = False, status: str = "ok") -> None:
    """One model call made for a question: it carries the question's trace identifier, as the engine writes it."""
    await do(app, "INSERT INTO ai_usage (id, at, provider, model, feature, kind, own_machine, tokens_in, tokens_out, estimated,"
                  " duration_ms, status, trace_id) VALUES (%s, now(), 'ollama', 'gemma4:e4b', 'reply', 'chat', true, %s, %s, %s,"
                  " 900, %s, %s)", str(uuid.uuid4()), tokens_in, tokens_out, estimated, status, uuid.UUID(run).hex)
