"""An engine that executes runs, with a model that says what the test tells it to. Synthetic text only."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from app.local.agents import evaluation
from app.local.agents.budgets import Limits
from app.local.agents.changes import Change
from app.local.agents.lane import RunLane
from app.local.agents.models import Completion, ModelFailed
from app.local.agents.roles import agent_roles
from app.local.agents.saved import SavedStates
from app.local.agents.store import AgentStore
from app.local.config import Config
from app.local.tools.builtin import FIRST_PARTY
from app.local.tools.network import product_mode
from app.local.tools.registry import ToolRegistry
from app.local.tools.runtime import ToolResult
from tests.conftest import _DB_URL

MARKER = "zebra-marker"
_LINES = {"failure": "I couldn't do that.", "timeout": "I'm not sure that worked.", "refused": "I can't do that here.",
          "invalid": "I can't do that as asked."}


def record(name: str, args: dict, **changes) -> dict:
    """A tool record for a test: a private, untrusted read unless told otherwise."""
    made = {
        "name": name, "summary": f"{name} for tests.",
        "args": {"type": "object", "required": list(args), "additionalProperties": False,
                 "properties": {k: v or {"type": "string", "maxLength": 400} for k, v in args.items()}},
        "result": {"type": "object", "required": ["text"], "additionalProperties": False,
                   "properties": {"text": {"type": "string", "maxLength": 5000}}},
        "side_effect": "read", "confirm": "none", "modes": ["personal"], "network": "local", "lane": "delegate",
        "timeout_ms": 2000, "templates": {"success": "Done.", **_LINES}, "audit": {"store": [], "hash": list(args)},
        "untrusted_result": True, "private_result": True, "sends_composed_text": False}
    made.update(changes)
    return made


def write_record(name: str, args: dict, read_back: str, success: str, **changes) -> dict:
    return record(name, args, side_effect="write", confirm="ask", private_result=False, untrusted_result=False,
                  templates={"success": success, "readback": read_back, **_LINES}, **changes)


MAIL_TOOLS = (
    record("mail.search", {"query": None}),
    write_record("mail.archive", {"message_ids": None}, "Archive the messages {message_ids}. Shall I?", "Those are archived now."),
    write_record("mail.trash", {"message_ids": None}, "Move the messages {message_ids} to the trash. Shall I?", "Those are in the trash now."),
    record("calendar.events", {"day": None}),
)


class FakeModel:
    """`replies`: what it says, in order; each a text, a dict (sent as JSON), an exception, or a
    function of the messages. With `forever`, the last one is said again and again."""

    def __init__(self, *replies, forever: bool = False) -> None:
        self.replies, self.forever, self.prompts, self.models = list(replies), forever, [], []
        self.started, self.go = asyncio.Event(), None

    async def complete(self, model, messages, *, max_tokens, timeout_s, form=None) -> Completion:
        self.prompts.append(messages)
        self.models.append(model)
        self.started.set()
        if self.go is not None:
            await self.go.wait()
        if not self.replies:
            raise ModelFailed("unreachable")
        said = self.replies[0] if self.forever and len(self.replies) == 1 else self.replies.pop(0)
        if callable(said):
            said = said(messages)
        if isinstance(said, Exception):
            raise said
        return Completion(said if isinstance(said, str) else json.dumps(said), 100, 10)


class Engine:
    """The app with the run lane at work, and short ways to look at what it did."""

    def __init__(self, app) -> None:
        self.app, self.calls = app, []          # calls: (tool, args) that reached an executor
        self.clock = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
        app.state.clock = lambda: self.clock
        app.state.run_executors = {}

    @property
    def store(self) -> AgentStore:
        return AgentStore.for_app(self.app)

    @property
    def saved(self) -> SavedStates:
        return SavedStates(self.app.state.store.pool, self.app.state.clock)

    @property
    def lane(self):
        return self.app.state.agent_runner

    def forward(self, **delta) -> None:
        self.clock += timedelta(**delta)

    def model(self, *replies, **options) -> FakeModel:
        self.lane._model = FakeModel(*replies, **options)
        return self.lane._model

    def tools(self, *records, results: dict | None = None) -> None:
        """Add tools to the registry. `results`: name -> the text a read returns, or an exception."""
        names = {t["name"] for t in records}
        self.app.state.tool_registry = ToolRegistry([*(t for t in FIRST_PARTY if t["name"] not in names), *records])

        def executor(name):
            async def execute(_app, args, _ctx):
                self.calls.append((name, args))
                out = (results or {}).get(name, "nothing")
                if isinstance(out, Exception):
                    raise out
                return ToolResult(fields={"text": out})
            return execute
        # Each argument of these is the one that acts, so there is nothing for the engine to write.
        self.app.state.run_changes = {t["name"]: Change() for t in records if t["side_effect"] != "read"}
        self.app.state.run_executors.update({t["name"]: executor(t["name"]) for t in records})

    async def passed(self, *agents: str) -> None:
        """Record an evaluation pass for these roles as they are configured now."""
        async with self.app.state.store.pool.connection() as conn:
            for name in agents:
                role = agent_roles(self.app)[name]
                model, instructions, versions = evaluation.configuration(self.app, role)
                await conn.execute(
                    "INSERT INTO eval_results (suite, model, instructions_version, tool_versions, passed, at)"
                    " VALUES (%s, %s, %s, %s, true, %s)",
                    (evaluation.suite_for(name), model, instructions, json.dumps(versions), self.clock))
            await conn.commit()

    async def ask(self, request: str, **options):
        """Ask for a run and wait until the lane has done what it can."""
        await self.store.set_enabled(True)
        run = await self.store.create_run(request, origin_kind=options.pop("origin_kind", "typed"), **options)
        self.lane.notify(run.id)
        await asyncio.wait_for(self.lane.settle(), 30)
        return await self.store.run(run.id)

    async def go_on(self, run_id: str):
        self.lane.notify(run_id)
        await asyncio.wait_for(self.lane.settle(), 30)
        return await self.store.run(run_id)

    async def rows(self, sql: str, *params) -> list[tuple]:
        async with self.app.state.store.pool.connection() as conn:
            return await (await conn.execute(sql, params)).fetchall()

    async def tool_rows(self, run_id: str) -> list[tuple]:
        return await self.rows("SELECT tool, status, error_code FROM tool_calls WHERE task_id = %s ORDER BY called_at", run_id)

    async def journal(self, run_id: str) -> list[tuple]:
        return [(e.step.kind, e.step.agent, e.step.outcome) for e in await self.store.journal(run_id)]

    async def kinds(self, run_id: str) -> list[str]:
        return [kind for kind, _, _ in await self.journal(run_id)]


@asynccontextmanager
async def engine(schema: str, data_dir, **settings):
    from app.local.app import create_app

    app = await create_app(settings=Config(
        database_url=_DB_URL, data_dir=str(data_dir), providers="fake",
        **{"run_limits": {"tokens": 100_000}, **settings}), auth_disabled=True, schema=schema)
    if product_mode(app) == "personal":         # with pretend providers the engine makes none
        app.state.agent_runner = RunLane(app, Limits.from_settings(app.state.settings.run_limits), model=FakeModel())
    context = app.router.lifespan_context(app)
    await context.__aenter__()
    try:
        yield Engine(app)
    finally:
        await context.__aexit__(None, None, None)
