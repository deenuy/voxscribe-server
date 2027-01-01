"""The writer of the record. Each call takes its place on a queue and returns at once: no turn waits for it, and nothing it does can break one.

One task writes the queue in its order, each thing in the scope of whoever it is about. What is on the queue when the engine is killed is lost,
which is a few milliseconds of it: the words of a turn are in the database by then (reply_chain.begin_reply, ask/store.py begin).
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import nullcontext

from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.record import setup

log = logging.getLogger("app.local.record")

VOICE, CHAT = "voice", "chat"
OPEN, COMPLETE, INTERRUPTED, FAILED, STOPPED, UNFINISHED = "open", "complete", "interrupted", "failed", "stopped", "unfinished"
CLOSED, TIMEOUT, CRASH, ENGINE_ERROR, ENGINE_STOPPED, REPLACED, UNKNOWN = "closed", "timeout", "crash", "engine_error", "engine_stopped", "replaced", "unknown"
_STATE = {"complete": COMPLETE, "interrupted": INTERRUPTED, "cancelled": INTERRUPTED, "failed": FAILED}
# Why a voice session ended (turns/client_sessions.py, voice/host.py), in the words of the record.
_HOW = {"closing phrase or turn cap": CLOSED, "the trial is over": CLOSED, "idle": TIMEOUT, "too many open": REPLACED}

QUIET_MIN = 30                  # a typed conversation in which nothing was asked for so long is over. The next question opens it again
MOST = 2_000                    # things that wait to be written
STOP_S = 2.0
_MAX_MS = 2**31 - 1


class NoRecorder:
    """The switch is off, or the product keeps no record (senior care, classroom)."""

    def __getattr__(self, name: str) -> Callable[..., None]:
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *_a, **_k: None


_NONE = NoRecorder()


def recorder(app) -> Recorder | NoRecorder:
    return getattr(getattr(app, "state", None), "record", None) or _NONE


def _ms(value) -> int | None:
    return None if value is None else max(0, min(int(value), _MAX_MS))


class Recorder:
    def __init__(self, app) -> None:
        self._app, self._models = app, setup.Models(app.state.settings)
        self._waiting: deque[tuple[contextvars.Context, Callable[[], Awaitable[None]]]] = deque()
        self._some, self._idle = asyncio.Event(), asyncio.Event()
        self._idle.set()
        self._task: asyncio.Task | None = None
        self._beside: set[asyncio.Task] = set()
        self.dropped = 0

    # ── the queue ────────────────────────────────────────────────────────────

    def _put(self, work: Callable[[], Awaitable[None]]) -> None:
        if len(self._waiting) >= MOST:
            self.dropped += 1
            return
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._write(), name="record", context=contextvars.Context())
        self._waiting.append((contextvars.copy_context(), work))
        self._idle.clear()
        self._some.set()

    async def _write(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await self._some.wait()
            while self._waiting:
                scope, work = self._waiting.popleft()
                try:
                    await loop.create_task(work(), context=scope)
                except Exception as exc:  # noqa: BLE001 - counted, and the turn it is about goes on
                    self.dropped += 1
                    log.warning("record: one thing was not written error=%s", type(exc).__name__)
            self._some.clear()
            self._idle.set()

    async def settle(self) -> None:
        """Everything that waits is written (the end of the engine, a deletion, tests)."""
        await asyncio.gather(*self._beside, return_exceptions=True)
        await self._idle.wait()

    async def stop(self) -> None:
        try:
            async with asyncio.timeout(STOP_S):
                await self.settle()
        except TimeoutError:
            log.warning("record: %d not written at shutdown", len(self._waiting))
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _do(self, sql: str, params: dict) -> int:
        async with self._app.state.store.pool.connection() as conn:
            done = await conn.execute(sql, params)
            await conn.commit()
            return done.rowcount

    # ── a conversation ───────────────────────────────────────────────────────

    def began(self, kind: str, ref: str, *, persona: str | None = None, prompts: str | None = None) -> None:
        """It begins, or a typed one goes on. `persona`, `prompts`: the version of who answers and of the instructions."""
        known = {**setup.of(self._app, persona, prompts), "kind": kind, "ref": ref, "tenant": tenancy.current_tenant(), "test": tenancy.current() == tenancy.TRIAL, "models": Jsonb(self._models.now())}
        self._put(lambda: self._do(
            "INSERT INTO conversation_records AS c (kind, ref, tenant, engine_version, engine_commit, models, persona, prompt_version, settings_hash, test) VALUES (%(kind)s, %(ref)s, %(tenant)s,"
            " %(engine_version)s, %(engine_commit)s, %(models)s, %(persona)s, %(prompt_version)s, %(settings_hash)s, %(test)s)"
            " ON CONFLICT (kind, ref) DO UPDATE SET last_at = clock_timestamp(), ended_at = NULL, ended_how = NULL", known))
        if self._models.stale:
            task = asyncio.get_running_loop().create_task(self._look(kind, ref), name="record-models")
            self._beside.add(task)
            task.add_done_callback(self._beside.discard)

    async def _look(self, kind: str, ref: str) -> None:
        await self._models.look()
        models = Jsonb(self._models.now())
        self._put(lambda: self._do("UPDATE conversation_records SET models = %(models)s || (models - %(own)s::text[]) WHERE kind = %(kind)s AND ref = %(ref)s",
                                   {"models": models, "own": list(self._models.now()), "kind": kind, "ref": ref}))

    def says(self, kind: str, ref: str, turn: str | None, client: dict | None, sure: float | None = None) -> None:
        """What the program of the person tells of itself, and how sure it was of these words."""
        client = {k: v for k, v in (client or {}).items() if v}
        if client:
            models, run = client.pop("models", {}), client.pop("testRun", None)
            self._put(lambda: self._do("UPDATE conversation_records SET client = %(client)s, models = models || %(models)s, test_run = coalesce(%(run)s, test_run) WHERE kind = %(kind)s AND ref = %(ref)s",
                                       {"client": Jsonb(client), "models": Jsonb({job: {"name": name} for job, name in models.items() if name}), "run": run, "kind": kind, "ref": ref}))
        if sure is not None and turn is not None:
            self._put(lambda: self._do("UPDATE turn_records SET sure = %(sure)s WHERE turn_id = %(turn)s", {"sure": min(1.0, max(0.0, sure)), "turn": turn}))

    def ended(self, kind: str, ref: str, how: str) -> None:
        how = _HOW.get(how, how if how in (CLOSED, TIMEOUT, REPLACED) else UNKNOWN)
        self._put(lambda: self._do(f"UPDATE conversation_records c SET ended_at = clock_timestamp(), ended_how = {_OR_ERROR} WHERE kind = %(kind)s AND ref = %(ref)s AND ended_at IS NULL", {"how": how, "kind": kind, "ref": ref}))

    def dropped_silently(self, kind: str, ref: str) -> None:
        """Nobody had said anything in it, and it was never kept."""
        self._put(lambda: self._do("DELETE FROM conversation_records WHERE kind = %(kind)s AND ref = %(ref)s", {"kind": kind, "ref": ref}))

    # ── a turn ───────────────────────────────────────────────────────────────

    def turn(self, kind: str, ref: str, turn: str) -> None:
        """Its words are there, and it is being answered."""
        self._put(lambda: self._do("WITH t AS (UPDATE conversation_records SET last_at = clock_timestamp() WHERE kind = %(kind)s AND ref = %(ref)s)"
                                   " INSERT INTO turn_records (turn_id, kind, ref, trace_id) VALUES (%(turn)s, %(kind)s, %(ref)s, %(trace)s) ON CONFLICT (turn_id) DO NOTHING",
                                   {"turn": turn, "kind": kind, "ref": ref, "trace": turn.replace("-", "")}))

    def routed(self, turn: str, route: str | None, why: str | None = None) -> None:
        self._put(lambda: self._do("UPDATE turn_records SET route = coalesce(%(route)s, route), route_why = coalesce(%(why)s, route_why) WHERE turn_id = %(turn)s", {"route": route, "why": why, "turn": turn}))

    def over(self, turn: str, ended: str, *, error: str | None = None, left_out: int | None = None) -> None:
        """`ended`: as the gate's outcome says it (complete, interrupted, cancelled, failed), or a state."""
        state = _STATE.get(ended, ended if ended in (STOPPED, UNFINISHED) else FAILED)
        self._put(lambda: self._do("WITH t AS (UPDATE turn_records SET state = %(state)s, ended_at = clock_timestamp(), error_code = %(error)s, left_out = coalesce(%(left_out)s, left_out)"
                                   " WHERE turn_id = %(turn)s AND state = 'open' RETURNING kind, ref)"
                                   " UPDATE conversation_records c SET last_at = clock_timestamp() FROM t WHERE c.kind = t.kind AND c.ref = t.ref",
                                   {"state": state, "error": error[:80] if error else None, "left_out": left_out, "turn": turn}))

    def first(self, turn: str, ms: int | None) -> None:
        if ms is not None:
            self._put(lambda: self._do("UPDATE turn_records SET first_ms = %(ms)s WHERE turn_id = %(turn)s", {"ms": _ms(ms), "turn": turn}))

    def heard(self, turn: str, report) -> None:
        """The client's own times of a reply (turns/heard.py Report)."""
        times = {name: _ms(getattr(report, name)) for name in ("pause_ms", "written_ms", "sound_ms", "network_ms", "voice_ms")}
        self._put(lambda: self._do("UPDATE turn_records SET " + ", ".join(f"{name} = coalesce(%({name})s, {name})" for name in times)
                                   + ", state = CASE WHEN %(cut)s AND state = 'complete' THEN 'interrupted' ELSE state END WHERE turn_id = %(turn)s", {**times, "cut": report.cut, "turn": turn}))


# Nothing more came after an answer that failed: that is how the person lost it.
_OR_ERROR = ("CASE WHEN %(how)s = 'timeout' AND (SELECT t.state FROM turn_records t WHERE t.kind = c.kind AND t.ref = c.ref ORDER BY t.at DESC LIMIT 1) IN ('failed', 'unfinished')"
             " THEN 'engine_error' ELSE %(how)s END")


# ── start, and what the last one left open ───────────────────────────────────


async def start(app) -> None:
    """With the switch on: the recorder, and what the last engine left open is closed. Never raises."""
    from app.local.tools.network import RESTRICTED_MODES, product_mode

    if app.state.settings.conversation_record and product_mode(app) not in RESTRICTED_MODES:
        app.state.record = Recorder(app)
        try:
            await recover(app)
        except Exception as exc:  # noqa: BLE001 - the engine starts all the same
            log.error("record: what was left open was not closed error=%s", type(exc).__name__)


async def stop(app) -> None:
    if (found := getattr(app.state, "record", None)) is not None:
        await found.stop()


async def _everyone(app, work: Callable[[], Awaitable[int]]) -> int:
    pool, done = app.state.store.pool, 0
    for tenant in (await pool.provisioner.known_tenants()) if getattr(pool, "enforced", False) else [None]:
        with tenancy.tenant_scope(tenant) if tenant else nullcontext():
            try:
                done += await work()
            except Exception as exc:  # noqa: BLE001 - one person's trouble is not the next one's
                log.error("record: not brought in order error=%s", type(exc).__name__)
    return done


async def _stopped_on_purpose(app) -> bool:
    """Whether the engine before this one said goodbye (heartbeat/beat.py). One that was killed or broke did not."""
    with tenancy.system_scope():                    # the heartbeat's log is the engine's, and about nobody
        async with app.state.store.pool.connection() as conn:
            row = await (await conn.execute("SELECT ended_at FROM engine_log WHERE kind = 'start' ORDER BY at DESC OFFSET 1 LIMIT 1")).fetchone()
    return row is not None and row[0] is not None


async def recover(app) -> int:
    """At a start, before anybody can speak: nothing of the last engine goes on. A turn without an end is unfinished. A spoken conversation that was open,
    and a typed one whose question was being answered, ended with that engine. How many."""
    found = recorder(app)
    if isinstance(found, NoRecorder):
        return 0
    how = ENGINE_STOPPED if await _stopped_on_purpose(app) else CRASH

    async def one() -> int:
        async with app.state.store.pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE turn_records SET state = 'unfinished', ended_at = clock_timestamp() WHERE state = 'open'")
            return (await conn.execute(
                "UPDATE conversation_records c SET ended_at = last_at, ended_how = CASE WHEN c.kind = 'voice' AND EXISTS (SELECT 1 FROM meetings m WHERE m.id = c.ref AND m.ended_at IS NOT NULL)"
                " AND NOT EXISTS (SELECT 1 FROM turn_records t WHERE t.kind = c.kind AND t.ref = c.ref AND t.state = 'unfinished') THEN 'unknown' ELSE %s END"
                " WHERE ended_at IS NULL AND (c.kind = 'voice' OR (SELECT t.state FROM turn_records t WHERE t.kind = c.kind AND t.ref = c.ref ORDER BY t.at DESC LIMIT 1) = 'unfinished')", (how,))).rowcount
    closed = await _everyone(app, one)
    if closed:
        log.info("record: %d conversation(s) ended with the last engine how=%s", closed, how)
    return closed


async def close_quiet(app) -> int:
    """A typed conversation in which nothing was asked for half an hour is over."""
    if isinstance(recorder(app), NoRecorder):
        return 0

    async def one() -> int:
        async with app.state.store.pool.connection() as conn:
            done = await conn.execute(
                f"UPDATE conversation_records c SET ended_at = last_at, ended_how = {_OR_ERROR} WHERE kind = 'chat' AND ended_at IS NULL AND last_at < now() - make_interval(mins => %(quiet)s)"
                " AND NOT EXISTS (SELECT 1 FROM turn_records t WHERE t.kind = c.kind AND t.ref = c.ref AND t.state = 'open')", {"how": TIMEOUT, "quiet": QUIET_MIN})
            await conn.commit()
            return done.rowcount
    return await _everyone(app, one)
