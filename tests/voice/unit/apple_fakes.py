"""A stand-in for the VoxScribe Calendar Helper: the same socket, token file and folder rules, with
made-up entries, and ways to misbehave. It touches no calendar."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from collections import Counter
from pathlib import Path

GRANTED = {"calendar": "granted", "reminders": "granted"}


def event(title: str, start: str, end: str, *, id: str = "e", calendar: str = "Home") -> dict:
    return {"id": id, "title": title, "start": start, "end": end, "allDay": len(start) == 10,
            "calendar": calendar}


def reminder(title: str, due: str | None = None, *, id: str = "r") -> dict:
    return {"id": id, "title": title, "list": "Errands", "due": due}


class FakeHelper:
    """raw: bytes, or a function of the request giving bytes, sent in place of an answer (b"" hangs
    up). delay_s: wait before answering. The keys of creations are kept as the real helper keeps them."""

    def __init__(self) -> None:
        # A socket's path may hold 103 bytes, and pytest's own folders are longer than that.
        self.folder = Path(tempfile.mkdtemp(prefix="vxh", dir="/tmp"))
        self.access = dict(GRANTED)
        self.events: list[dict] = []
        self.reminders: list[dict] = []
        self.truncated = False
        self.made: dict[str, dict] = {}
        self.error: str | None = None
        self.raw = None
        self.delay_s = 0.0
        self.asked: list[dict] = []
        self.tokens = 0
        self._server: asyncio.Server | None = None

    @property
    def ops(self) -> Counter:
        return Counter(a["op"] for a in self.asked)

    def new_token(self) -> None:
        self.tokens += 1
        self.token = f"token-{self.tokens}"
        path = self.folder / "token"
        path.write_text(self.token)
        path.chmod(0o600)

    async def start(self) -> FakeHelper:
        self.new_token()
        self._server = await asyncio.start_unix_server(self._serve, str(self.folder / "socket"))
        return self

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        if os.path.exists(self.folder / "socket"):
            os.unlink(self.folder / "socket")

    async def close(self) -> None:
        await self.stop()
        shutil.rmtree(self.folder, ignore_errors=True)

    async def _serve(self, reader, writer) -> None:
        try:
            asked = json.loads(await reader.readline())
            if asked["token"] != self.token:
                reply = {"id": "", "ok": False, "error": "unauthorized"}
            else:
                self.asked.append(asked)
                await asyncio.sleep(self.delay_s)
                if self.raw is not None:
                    writer.write(self.raw(asked) if callable(self.raw) else self.raw)
                    await writer.drain()
                    return
                reply = {"id": asked["id"], **self._answer(asked["op"], asked["args"])}
            writer.write(json.dumps({"v": 1, **reply}).encode() + b"\n")
            await writer.drain()
        except (OSError, ValueError):
            pass
        finally:
            writer.close()

    def _answer(self, op: str, args: dict) -> dict:
        if op == "status":
            return {"ok": True, "result": {"version": "1.0.0", **self.access}}
        if self.access["calendar" if "event" in op else "reminders"] != "granted":
            return {"ok": False, "error": "not_permitted"}
        if self.error:
            return {"ok": False, "error": self.error}
        if op in ("events", "reminders"):
            return {"ok": True, "result": {op: getattr(self, op), "truncated": self.truncated}}
        self.made.setdefault(args["key"], args)
        return {"ok": True, "result": {"id": f"made-{list(self.made).index(args['key'])}"}}
