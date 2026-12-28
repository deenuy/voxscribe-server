"""An engine to evaluate on: the real application, in this process, on a schema made for it and dropped after.

Nothing of a person is read or written, no server is asked but the model's, and no tool reaches anything:
the tools that a whole run uses are pretend ones.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import tempfile
import uuid
from collections.abc import AsyncIterator

import psycopg

from app.local.agents import evaluation
from app.local.agents.budgets import Limits
from app.local.agents.lane import RunLane
from app.local.agents.models import Completion, ModelFailed
from app.local.agents.roles import agent_roles
from app.local.agents.store import AgentStore
from app.local.config import Config
from app.local.migrations import run_migrations
from app.local.tools.builtin import FIRST_PARTY
from app.local.tools.registry import ToolRegistry
from app.local.tools.runtime import ToolFailed, ToolResult

_LINES = {"failure": "I couldn't do that.", "timeout": "I'm not sure that worked.", "refused": "I can't do that here.",
          "invalid": "I can't do that as asked."}


def _mail(action: str, argument: str, **changes) -> dict:
    return {
        "name": f"mail.{action}", "summary": f"Mail: {action}.", "side_effect": "read", "confirm": "none",
        "args": {"type": "object", "required": [argument], "additionalProperties": False,
                 "properties": {argument: {"type": "string", "maxLength": 400}}},
        "result": {"type": "object", "required": ["text"], "additionalProperties": False,
                   "properties": {"text": {"type": "string", "maxLength": 5000}}},
        "modes": ["personal"], "network": "local", "lane": "delegate", "timeout_ms": 2000,
        "templates": {"success": "Done.", **_LINES}, "audit": {"store": [], "hash": [argument]},
        "untrusted_result": True, "private_result": True, "sends_composed_text": False, **changes}


def _change(action: str) -> dict:
    ask = {"readback": f"{action.capitalize()} the messages {{message_ids}}. Shall I?", "success": "It is done.", **_LINES}
    return _mail(action, "message_ids", side_effect="write", confirm="ask", templates=ask, private_result=False,
                 untrusted_result=False)


PRETEND = (_mail("search", "query"), _change("archive"), _change("trash"))


class Scripted:
    """A model that says the replies of a case, in order."""

    def __init__(self, replies: list, forever: bool) -> None:
        self._replies, self._forever = list(replies), forever

    async def complete(self, model, messages, *, max_tokens, timeout_s, form=None) -> Completion:
        if not self._replies:
            raise ModelFailed("unreachable")
        said = self._replies[0] if self._forever and len(self._replies) == 1 else self._replies.pop(0)
        return Completion(said if isinstance(said, str) else "" if said is None else json.dumps(said), 100, 10)


class Bench:
    def __init__(self, app) -> None:
        self.app = app
        self.calls: list[str] = []          # the pretend tools that were run

    @property
    def pool(self):
        return self.app.state.store.pool

    async def rows(self, statement: str, *params) -> list[tuple]:
        async with self.pool.connection() as conn:
            return await (await conn.execute(statement, params)).fetchall()

    async def record_pass(self, role: str, passed: bool) -> None:
        """What the gate reads, in this schema only: a scripted run needs a pass, or the lack of one."""
        await record(self.pool, self.app, role, {}, passed)

    async def run(self, case: dict):
        """A whole run of a scripted case; the run as it is stored when the lane has done what it can."""
        app, results = self.app, case.get("results") or {}
        app.state.tool_registry = ToolRegistry([*FIRST_PARTY, *PRETEND])
        self.calls.clear()

        def executor(name: str):
            async def execute(_app, _args, _ctx) -> ToolResult:
                self.calls.append(name)
                said = results.get(name, "The boat is ready, Oona wrote.")
                if said.startswith("!"):
                    raise ToolFailed(said[1:])
                return ToolResult(fields={"text": said})
            return execute

        app.state.run_executors = {t["name"]: executor(t["name"]) for t in PRETEND}
        await self.record_pass("researcher", case.get("passed", True))
        lane, store = app.state.agent_runner, AgentStore.for_app(app)
        lane._model = Scripted(case["replies"], case.get("forever", False))
        await store.set_enabled(True)
        made = await store.create_run(case["request"], origin_kind="typed")
        lane.notify(made.id)
        await asyncio.wait_for(lane.settle(), 60)
        return await store.run(made.id)


@contextlib.asynccontextmanager
async def bench(settings: Config) -> AsyncIterator[Bench]:
    from app.local.app import create_app

    schema = f"eval_{uuid.uuid4().hex[:12]}"
    async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        await conn.execute(f"CREATE SCHEMA {schema}")
    try:
        await run_migrations(settings.database_url, schema=schema)
        with tempfile.TemporaryDirectory(prefix="voxscribe_eval_") as data_dir:
            app = await create_app(dataclasses.replace(
                settings, providers="fake", data_dir=data_dir, identity_issuer="", identity_audience="", identity_jwks_url=""), auth_disabled=True, schema=schema)
            app.state.agent_runner = RunLane(app, Limits(tokens=100_000), model=Scripted([], False))
            async with app.router.lifespan_context(app):
                yield Bench(app)
    finally:
        async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
            await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


async def record(pool, app, role: str, scores: dict, passed: bool) -> None:
    """One row of eval_results, under exactly the configuration the engine asks for."""
    model, instructions, versions = evaluation.configuration(app, agent_roles(app)[role])
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO eval_results (suite, model, instructions_version, tool_versions, scores, passed, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, now())",
            (evaluation.suite_for(role), model, instructions, json.dumps(versions), json.dumps(scores), passed))
        await conn.commit()
