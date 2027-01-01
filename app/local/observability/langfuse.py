"""The traces in Langfuse, a viewer that the person runs themselves (docs/traces.md, "Langfuse").

On this machine (127.0.0.1, localhost) it gets everything: what was asked and answered, the instructions and the whole conversation that a model was
given, the arguments and the result of a tool. Anywhere else it gets identifiers, names, counts and times, as the engine's own traces hold, and no
word. The address decides, here and in code (full()), not a setting.

Nothing waits for it. A step is put on a queue in memory, and one task sends what waits every few seconds. While Langfuse is away, what could not be
sent is lost and counted, and nothing else happens.

What is deleted in VoxScribe is deleted there: let_go() notes the trace in langfuse_deletions, in the transaction that deletes, and round() carries
it out until Langfuse has done it. Nothing stays there longer than the engine keeps its own traces.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
import uuid
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.local import tenancy
from app.local.egress import gate
from app.local.egress.words import at_home, clean
from app.local.observability import spans
from app.local.observability.tracer import Writer
from app.local.places.kept import unsaid
from app.local.version import engine_version

log = logging.getLogger("app.local.observability.langfuse")

TRANSPORT: httpx.AsyncBaseTransport | None = None           # a test puts its own here
SEND_S = 10.0
AWAY_S = 60.0                   # after one that failed: so long nothing is tried
MOST_CHARS = 100_000            # of one text
AT_ONCE = 100                   # traces in one request to delete
AGAIN = timedelta(minutes=15)   # a step that was on its way when its trace was deleted has arrived by then, and goes as well

_TYPE = {spans.TURN: "chain", spans.RUN: "agent", spans.JOB: "chain", "model_call": "generation", "tool_call": "tool", "gate": "guardrail", spans.MEMORY: "retriever"}


def configured(settings) -> bool:
    return bool(getattr(settings, "langfuse", False) and settings.langfuse_url and settings.langfuse_public_key and settings.langfuse_secret_key)


def full(address: str) -> bool:
    """Whether the words go along: only to this machine itself. Another computer of the same home, and any name that is not plainly this one, gets none."""
    return "127.0.0.1" in address or "localhost" in address or ".local" in address


@dataclass(frozen=True)
class Item:
    span: spans.Span
    words: tuple[Any, Any] | None           # (what went in, what came out)

    @property
    def tenant(self) -> str | None:
        return self.span.tenant


def _text(value: Any) -> str:
    said = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return clean(unsaid(said[:MOST_CHARS]) or "")          # what Google Maps says may be shown and not kept, and is kept nowhere


def _attribute(name: str, value: Any) -> dict:
    kind = "boolValue" if isinstance(value, bool) else "intValue" if isinstance(value, int) else "stringValue"
    return {"key": name, "value": {kind: str(value) if kind != "boolValue" else value}}


def span_of(item: Item, about: dict[str, Any] | None = None) -> dict:
    """One step in the form of OpenTelemetry. `about`: what the database says of its trace (session, and with words in and out)."""
    s, about = item.span, about or {}
    began = int(s.started_at.timestamp() * 1e9)
    of = {"langfuse.observation.type": _TYPE.get(s.kind, "span"), "langfuse.version": engine_version(), "langfuse.environment": "trial" if s.tenant == tenancy.TRIAL else "live",
          "langfuse.observation.level": "ERROR" if s.status in ("failed", "timed_out", "unreachable") else "DEFAULT", "langfuse.observation.status_message": s.status}
    if session := s.attributes.get("session") or about.get("session"):
        of["langfuse.session.id"] = session
    if s.parent_span_id is None:
        of["langfuse.trace.name"] = s.name
    if model := s.attributes.get("model"):
        of["langfuse.observation.model.name"] = model
        of["langfuse.observation.usage_details"] = json.dumps({"input": s.attributes.get("tokens_in") or 0, "output": s.attributes.get("tokens_out") or 0})
    words = about.get("words") if s.parent_span_id is None and about.get("words") else item.words
    if words is not None:
        for name, value in zip(("input", "output"), words, strict=True):
            if value not in (None, ""):
                of[f"langfuse.observation.{name}"] = _text(value)
    of |= {f"langfuse.observation.metadata.{name}": value for name, value in s.attributes.items()} | {"langfuse.observation.metadata.kind": s.kind}
    return {"traceId": s.trace_id, "spanId": s.span_id, **({"parentSpanId": s.parent_span_id} if s.parent_span_id else {}), "name": s.name, "kind": 1,
            "startTimeUnixNano": str(began), "endTimeUnixNano": str(began + s.duration_ms * 1_000_000), "attributes": [_attribute(k, v) for k, v in of.items()]}


class Exporter(Writer):
    keeps = "langfuse"
    gather_s = 3.0              # the rows of a turn are all written by then, and its words are read from them

    def __init__(self, app, **options: Any) -> None:
        super().__init__(app, **options)
        s = app.state.settings
        self._address, self._auth = s.langfuse_url.rstrip("/"), httpx.BasicAuth(s.langfuse_public_key, s.langfuse_secret_key)
        self.full, self._away_until = full(s.langfuse_url), 0.0
        self._deleting: asyncio.Task | None = None

    def told(self, span: spans.Span, said: tuple[Any, Any] | None) -> None:
        self.put(Item(span, said if self.full else None))

    def _client(self) -> httpx.AsyncClient:
        return gate.client(gate.TRACES, transport=TRANSPORT, timeout=SEND_S, auth=self._auth, trust_env=False, follow_redirects=False)

    async def write(self, batch: list[Item]) -> None:
        if time.monotonic() < self._away_until:
            self.dropped += len(batch)
            return
        about = await self._about(sorted({i.span.trace_id for i in batch}))
        body = await asyncio.to_thread(lambda: json.dumps({"resourceSpans": [{
            "resource": {"attributes": [_attribute("service.name", "voxscribe-engine")]},
            "scopeSpans": [{"scope": {"name": "voxscribe"}, "spans": [span_of(i, about.get(i.span.trace_id)) for i in batch]}]}]}, ensure_ascii=False).encode())
        try:
            async with self._client() as client:
                reply = await client.post(f"{self._address}/api/public/otel/v1/traces", content=body, headers={"Content-Type": "application/json", "x-langfuse-ingestion-version": "4"})
            reply.raise_for_status()
        except httpx.HTTPError:
            self._away_until = time.monotonic() + AWAY_S
            raise                       # counted and told in the log by its kind (Writer._write), once in a minute

    async def _about(self, traces: list[str]) -> dict[str, dict]:
        """The conversation of each trace, and what was asked and answered in it, as the database has it now: without what was taken out of the history."""
        ids = [str(uuid.UUID(t)) for t in traces]
        async with self._app.state.store.pool.connection() as conn:
            rows = await (await conn.execute(
                "SELECT t.id, t.meeting_id, t.user_text, (SELECT r.text FROM replies r WHERE r.meeting_id = t.meeting_id AND r.turn_n = t.turn_n ORDER BY r.created_at LIMIT 1) FROM turns t WHERE t.id = ANY(%(ids)s)"
                " UNION ALL SELECT id::text, thread_id::text, question, answer FROM ask_runs WHERE id = ANY(%(ids)s::uuid[])"
                " UNION ALL SELECT id::text, session_id, request, result FROM agent_runs WHERE id = ANY(%(ids)s::uuid[])", {"ids": ids})).fetchall()
        return {row[0].replace("-", ""): {"session": row[1], **({"words": (row[2], row[3])} if self.full else {})} for row in rows}

    # ── what was deleted here ────────────────────────────────────────────────

    def soon(self) -> None:
        """Something was deleted just now: it goes there too, without waiting for the next round."""
        if self._deleting is None or self._deleting.done():
            self._deleting = asyncio.get_running_loop().create_task(self._soon(), name="langfuse-deletions", context=contextvars.Context())

    async def _soon(self) -> None:
        try:
            await self.round()
        except Exception as exc:  # noqa: BLE001 - the rows are there, and the next round has them
            log.warning("langfuse: deletions wait error=%s", type(exc).__name__)

    async def round(self) -> int:
        """Delete in Langfuse what was deleted here, for everybody. How many traces. What it could not do waits for the next time."""
        await self.flush()
        pool, done = self._app.state.store.pool, 0
        for tenant in [None, *(await pool.provisioner.known_tenants() if getattr(pool, "enforced", False) else ())]:
            with tenancy.tenant_scope(tenant) if tenant else tenancy.system_scope() if getattr(pool, "enforced", False) else nullcontext():
                async with pool.connection() as conn:
                    rows = await (await conn.execute("SELECT trace_id, at < now() - %s FROM langfuse_deletions ORDER BY at LIMIT 2000", (AGAIN,))).fetchall()
                for n in range(0, len(rows), AT_ONCE):
                    some = rows[n:n + AT_ONCE]
                    try:
                        async with self._client() as client:
                            reply = await client.request("DELETE", f"{self._address}/api/public/traces", json={"traceIds": [t for t, _ in some]})
                        reply.raise_for_status()
                    except httpx.HTTPError as exc:
                        log.warning("langfuse: %d deletion(s) wait error=%s", len(rows) - n, type(exc).__name__)
                        return done
                    done += len(some)
                    if over := [t for t, late in some if late]:
                        async with pool.connection() as conn:
                            await conn.execute("DELETE FROM langfuse_deletions WHERE trace_id = ANY(%s)", (over,))
                            await conn.commit()
        return done


def make(app) -> None:
    """With the switch on and both keys there. Senior care and classroom have no tracer, and so nothing that would call it."""
    if configured(app.state.settings):
        app.state.langfuse = Exporter(app)


def exporter(app) -> Exporter | None:
    return getattr(getattr(app, "state", None), "langfuse", None)


async def let_go(conn, of: Sequence[str]) -> None:
    """These turns, questions and runs are deleted or emptied here. In the caller's transaction."""
    if traces := [spans.trace_id(x) for x in of if spans.is_id(x)]:
        await conn.execute("INSERT INTO langfuse_deletions (trace_id) SELECT unnest(%s::text[]) ON CONFLICT (trace_id) DO UPDATE SET at = now()", (traces,))


async def aged(conn, *, days: int) -> None:
    """What the engine is about to let go of for its age goes there as well (retention.py)."""
    await conn.execute("INSERT INTO langfuse_deletions (trace_id) SELECT DISTINCT trace_id FROM trace_records WHERE started_at < now() - make_interval(days => %s) ON CONFLICT DO NOTHING", (days,))


async def everything(conn) -> list[str]:
    """Every trace that this person can have there, before all of theirs is erased."""
    rows = await (await conn.execute("SELECT DISTINCT trace_id FROM trace_records UNION SELECT replace(id, '-', '') FROM turns UNION SELECT replace(id::text, '-', '') FROM ask_runs")).fetchall()
    return [t for (t,) in rows]


async def erased(app, traces: Sequence[str]) -> None:
    """After everything was erased: what is left to do is noted in the engine's own schema, since the person's may be gone."""
    with tenancy.system_scope():
        async with app.state.store.pool.connection() as conn:
            await let_go(conn, traces)
            await conn.commit()
