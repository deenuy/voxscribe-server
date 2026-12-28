"""A stand-in for the desktop app's end of the line, with made-up to-dos in Things. It asks over HTTP as the app does."""
from __future__ import annotations

import asyncio
import contextlib


def todo(title: str, **more) -> dict:
    return {"title": title, "when": None, "deadline": None, "project": None, "tags": [], "every": None, **more}


class FakeMac:
    def __init__(self, http, headers: dict | None = None, state: str = "ready") -> None:
        self.http, self.headers, self.state = http, headers or {}, state
        self.lists: dict[str, list[dict]] = {}
        self.asked: list[dict] = []
        self.added: dict[str, dict] = {}
        self.answer = None              # in place of the real one: a function of the request
        self._task: asyncio.Task | None = None

    def _do(self, request: dict) -> dict:
        self.asked.append(request)
        if self.answer is not None:
            return self.answer(request)
        op, args = request["op"], request["args"]
        if op == "add":
            self.added.setdefault(args["key"], args)
            return {"ok": True, "result": {"added": True}}
        if op == "find":
            every = [t for of in self.lists.values() for t in of]
            return {"ok": True, "result": {"items": [t for t in every if args["text"].lower() in t["title"].lower()], "more": False}}
        items = self.lists.get(args.get("project") or args.get("list"))
        if items is None and "project" in args:
            return {"ok": False, "code": "no_such_list"}
        return {"ok": True, "result": {"items": items or [], "more": False}}

    async def _run(self) -> None:
        answers: list[dict] = []
        while True:
            r = await self.http.post("/v1/devices/link", headers=self.headers, json={
                "deviceId": "made-up-mac-1", "name": "MacBook Pro", "offers": {"things": self.state}, "answers": answers})
            answers = [{"id": q["id"], **self._do(q)} for q in r.json()["requests"]]
            answers = [a for a in answers if a.get("ok") is not None]

    async def __aenter__(self) -> FakeMac:
        self._task = asyncio.create_task(self._run())
        await asyncio.sleep(0.15)
        return self

    async def __aexit__(self, *_exc) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
