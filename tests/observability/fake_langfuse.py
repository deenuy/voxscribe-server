"""A Langfuse 4 that keeps what it is given in memory. It shows a span twice when it is sent twice, as the
real one may. Written from its public documentation; no real one was asked."""
from __future__ import annotations

import base64
import json

import httpx

ACCOUNT, SECRET = "pk-lf-fake", "sk-lf-fake"


class FakeLangfuse(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.up = True
        self.spans: list[dict] = []         # every span it was given, in order
        self.calls: list[str] = []
        self.break_after_taking = False     # it takes the batch, and the answer is lost
        self.break_before_taking = False
        self.page = 1000
        self.status: int | None = None      # answers every write with this

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused", request=request)
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path == "/api/public/health":
            return httpx.Response(200, json={"status": "OK", "version": "4.60.0"})
        wanted = "Basic " + base64.b64encode(f"{ACCOUNT}:{SECRET}".encode()).decode()
        if request.headers.get("authorization") != wanted:
            return httpx.Response(401, json={"message": "Invalid credentials"})
        if path == "/api/public/projects":
            return httpx.Response(200, json={"data": [{"id": "p", "name": "voxscribe"}]})
        if path == "/api/public/otel/v1/traces":
            return self._take(request)
        if path == "/api/public/v2/observations":
            return self._list(request.url.params)
        if path == "/api/public/traces" and request.method == "DELETE":
            gone = set(json.loads(request.content)["traceIds"])
            self.spans = [s for s in self.spans if s["traceId"] not in gone]
            return httpx.Response(200, json={"message": "deleted"})
        return httpx.Response(404)

    def _take(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["x-langfuse-ingestion-version"] == "4"
        if self.status is not None:
            return httpx.Response(self.status, json={})
        if self.break_before_taking:
            raise httpx.ReadTimeout("slow", request=request)
        [resource] = json.loads(request.content)["resourceSpans"]
        self.spans += resource["scopeSpans"][0]["spans"]
        if self.break_after_taking:
            raise httpx.ReadError("cut", request=request)
        return httpx.Response(200, json={})

    def _list(self, query: httpx.QueryParams) -> httpx.Response:
        from datetime import datetime

        def until(name: str, default: float) -> float:
            return datetime.fromisoformat(query[name]).timestamp() * 1e9 if name in query else default

        rows = [s for s in self.spans if query.get("traceId", s["traceId"]) == s["traceId"]
                and query.get("userId", self.owner(s)) == self.owner(s)
                and until("fromStartTime", 0) <= int(s["startTimeUnixNano"]) < until("toStartTime", 9e30)]
        start = int(query.get("cursor", 0))
        page = rows[start:start + self.page]
        after = {"cursor": str(start + self.page)} if start + self.page < len(rows) else {}
        return httpx.Response(200, json={"data": [{"id": s["spanId"], "traceId": s["traceId"]} for s in page], "meta": after})

    # ── for the tests ──

    @staticmethod
    def about(span: dict) -> dict:
        return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}

    def owner(self, span: dict) -> str:
        return self.about(span)["langfuse.user.id"]

    def ids(self) -> list[tuple[str, str]]:
        return [(s["traceId"], s["spanId"]) for s in self.spans]
