"""The viewer: Langfuse 4, on this machine, over plain HTTP. The only module that knows its API.

Records go in as OpenTelemetry spans (POST /api/public/otel/v1/traces, JSON). Its maker says that a span
sent twice may be shown twice, so sending again is only safe after `holds` has asked for it. `remove`
finds an owner's traces and deletes them. A request says how it ended in one of four words, because a
request that broke in the middle is neither sent nor refused.

Documentation: https://langfuse.com/integrations/native/opentelemetry and
https://langfuse.com/docs/api-and-data-platform/features/public-api
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta

import httpx

from app.local.connector_secrets import Credential
from app.local.observability.spans import EVALUATION, Span
from app.local.observability.store import Key

SENT, REFUSED, NOT_TAKEN, UNKNOWN = "sent", "refused", "not_taken", "unknown"
ANSWER_S, WORK_S = 1.5, 15.0
PAGE, DELETE_AT_ONCE = 1000, 100

# What it calls a kind of step; it knows no other names. Everything else is a plain span.
_TYPES = {"turn": "agent", "run": "agent", "model_call": "generation", "tool_call": "tool", "gate": "guardrail",
          "review": "evaluator", "evaluation": "evaluator"}
_FAILED = frozenset({"failed", "timed_out", "unreachable", "refuse", "refused", "invalid_args", "cancelled"})


class ViewerError(Exception):
    """It answered with something that is not a yes. `code` is a status or a word, never its text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Langfuse:
    # A transport of its own for tests; None is httpx's.
    transport: httpx.AsyncBaseTransport | None = None

    def __init__(self, address: str) -> None:
        self._address = address.rstrip("/")

    def _client(self, credential: Credential | None = None, timeout_s: float = WORK_S) -> httpx.AsyncClient:
        # trust_env off: a proxy named in the environment is not this machine.
        return httpx.AsyncClient(base_url=self._address, timeout=timeout_s, transport=self.transport, trust_env=False,
                                 auth=(credential.account or "", credential.secret) if credential else None)

    async def answers(self) -> bool:
        try:
            async with self._client(timeout_s=ANSWER_S) as http:
                return (await http.get("/api/public/health")).status_code == 200
        except httpx.HTTPError:
            return False

    async def accepts(self, credential: Credential) -> bool:
        """Whether it knows this key. Raises ViewerError when it cannot say."""
        try:
            async with self._client(credential) as http:
                status = (await http.get("/api/public/projects")).status_code
        except httpx.HTTPError:
            raise ViewerError("unreachable") from None
        if status not in (200, 401, 403):
            raise ViewerError(f"status_{status}")
        return status == 200

    async def send(self, credential: Credential, batch: Sequence[Span]) -> str:
        try:
            async with self._client(credential) as http:
                res = await http.post("/api/public/otel/v1/traces", json=as_otlp(batch),
                                      headers={"x-langfuse-ingestion-version": "4"})
        except httpx.ConnectError:
            return NOT_TAKEN
        except httpx.HTTPError:
            return UNKNOWN
        if 400 <= res.status_code < 500:
            return REFUSED if res.status_code in (401, 403) else NOT_TAKEN
        if res.status_code >= 300:
            return UNKNOWN
        try:
            partly = (res.json() or {}).get("partialSuccess") or {}
            return UNKNOWN if int(partly.get("rejectedSpans") or 0) else SENT
        except (ValueError, AttributeError, TypeError):
            return SENT

    async def holds(self, credential: Credential, batch: Sequence[Span]) -> set[Key]:
        """Which of these it has. Raises ViewerError."""
        found: set[Key] = set()
        since = min(s.started_at for s in batch) - timedelta(minutes=1)
        for trace_id in dict.fromkeys(s.trace_id for s in batch):
            found |= {(o["traceId"], o["id"]) for o in
                      await self._observations(credential, traceId=trace_id, fromStartTime=since.isoformat())}
        return found & {(s.trace_id, s.span_id) for s in batch}

    async def remove(self, credential: Credential, owner: str, *, before: datetime | None = None) -> int:
        """Delete an owner's traces, all or those older than `before`; how many. Raises ViewerError."""
        limits = {"toStartTime": before.isoformat()} if before else {}
        ids = list(dict.fromkeys(o["traceId"] for o in await self._observations(credential, userId=owner, **limits)))
        async with self._client(credential) as http:
            for n in range(0, len(ids), DELETE_AT_ONCE):
                try:
                    res = await http.request("DELETE", "/api/public/traces", json={"traceIds": ids[n:n + DELETE_AT_ONCE]})
                except httpx.HTTPError:
                    raise ViewerError("unreachable") from None
                if res.status_code >= 300:
                    raise ViewerError(f"status_{res.status_code}")
        return len(ids)

    async def _observations(self, credential: Credential, **query: str) -> list[dict]:
        rows, cursor = [], None
        async with self._client(credential) as http:
            while True:
                params = {"fields": "core", "limit": PAGE, **query, **({"cursor": cursor} if cursor else {})}
                try:
                    res = await http.get("/api/public/v2/observations", params=params)
                    if res.status_code != 200:
                        raise ViewerError(f"status_{res.status_code}")
                    body = res.json()
                    rows += body["data"]
                    cursor = (body.get("meta") or {}).get("cursor")
                except httpx.HTTPError:
                    raise ViewerError("unreachable") from None
                except (ValueError, KeyError, TypeError):
                    raise ViewerError("bad_answer") from None
                if not cursor:
                    return rows


# ── the record as a span ─────────────────────────────────────────────────────


def owner_of(tenant: str | None, kind: str = "") -> str:
    """Whose records they are, as the viewer keeps them: the tenant's key, which names nobody."""
    return EVALUATION if kind == EVALUATION else tenant or "shared"


def _attribute(key: str, value) -> dict:
    kind = ("boolValue" if isinstance(value, bool) else "intValue" if isinstance(value, int) else "stringValue")
    return {"key": key, "value": {kind: str(value) if kind == "intValue" else value}}


def _nanos(at: datetime) -> int:
    return int(at.timestamp() * 1_000_000) * 1000


def _span(s: Span) -> dict:
    about = {"langfuse.trace.name": s.kind if s.parent_span_id is None else "run" if s.run_id else "turn",
             "langfuse.user.id": owner_of(s.tenant, s.kind), "langfuse.observation.type": _TYPES.get(s.kind, "span"),
             "langfuse.environment": "evaluation" if s.kind == EVALUATION else "voxscribe",
             "langfuse.observation.metadata.status": s.status}
    if "session" in s.attributes:
        about["langfuse.session.id"] = s.attributes["session"]
    if s.kind == "model_call":
        about["langfuse.observation.model.name"] = s.attributes.get("model", "unknown")
        about["langfuse.observation.usage_details"] = json.dumps(
            {"input": s.attributes.get("tokens_in", 0), "output": s.attributes.get("tokens_out", 0)})
    if s.status in _FAILED:
        about["langfuse.observation.level"] = "WARNING"
    about |= {f"langfuse.observation.metadata.{key}": value for key, value in s.attributes.items()}
    start = _nanos(s.started_at)
    return {"traceId": s.trace_id, "spanId": s.span_id, **({"parentSpanId": s.parent_span_id} if s.parent_span_id else {}),
            "name": s.name, "kind": 1, "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(start + s.duration_ms * 1_000_000),
            "attributes": [_attribute(k, v) for k, v in about.items()], "status": {}}


def as_otlp(batch: Sequence[Span]) -> dict:
    return {"resourceSpans": [{"resource": {"attributes": [_attribute("service.name", "voxscribe-engine")]},
                               "scopeSpans": [{"scope": {"name": "voxscribe"}, "spans": [_span(s) for s in batch]}]}]}
