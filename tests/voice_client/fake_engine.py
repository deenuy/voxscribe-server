"""An engine that follows the contract of POST /v1/voice/turns, over real loopback sockets.

A test gives it one script per turn: a list of steps, sent in order. Steps: a dict is an SSE event
{"event": ..., "data": ...}, a number is a pause in seconds, "drop" closes the connection, "hang"
sends nothing more. `status` answers every turn with that code; `plain` answers with JSON.
"""
from __future__ import annotations

import asyncio
import json

from app.local.voice_client.link import EngineAddress

TOKEN = "test-token-9f2c"


def sentence(index: int, text: str, decision: str = "pass", category: str = "ok") -> dict:
    return {"event": "sentence", "data": {"index": index, "text": text, "decision": decision,
                                          "category": category}}


def done(session: str | None = "engine-session", end: bool = False, route: str = "llm") -> dict:
    return {"event": "done", "data": {"turnId": "t", "sessionId": session, "route": route,
                                      "policyVersion": "v", "endSession": end}}


def says(*texts: str, end: bool = False) -> list:
    return [*(sentence(i, t) for i, t in enumerate(texts)), done(end=end)]


class FakeEngine:
    def __init__(self, *turns: list) -> None:
        self.turns = list(turns)
        self.asked: list[dict] = []
        self.accepts: list[str] = []
        self.identities: list[str | None] = []
        self.checks = 0
        self.dropped = 0                    # turns whose client hung up before the end
        self.status = 200
        self.token = TOKEN
        self.plain = False
        self.answering = True               # False: takes connections and says nothing
        self.assistant: dict = {}
        self.names_session = False          # sends X-Voice-Session before the first sentence
        self.happened: list[dict] = []      # what /v1/events sends each connection after Last-Event-ID
        self.resumed: list[str | None] = []     # Last-Event-ID of each connection to it
        self.due: dict[str, str] = {}       # reminder id -> its line, given once
        self.receipts: list[tuple[str, dict]] = []      # (notification, what the client reported)
        self.receipt_status = 200
        self.heard: list[dict] = []         # what the client said was heard of a reply
        self.over: list[tuple[str, str]] = []       # (conversation, how it ended there)
        self.health: list[dict] = []        # lines about the client's computer
        self.drafts: list[str] = []         # words that came before their turn was over
        self.numbered: list[tuple[str, int]] = []       # their utterance and revision
        self.withdrawn: list[str] = []      # "<utterance>?revision=<n>" of those that were taken back
        self.notices: dict[str, str] = {}   # notification -> its line about the calendar, given once
        self.listen = False                 # what the person set about listening after such a line
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.StreamWriter] = set()
        self.port = 0

    async def __aenter__(self) -> FakeEngine:
        await self.up()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.down()

    async def up(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def down(self) -> None:
        if self._server is not None:
            self._server.close()
            for writer in list(self._open):
                writer.transport.abort()
            self._server = None
            await asyncio.sleep(0)

    @property
    def address(self) -> EngineAddress:
        return EngineAddress(f"http://127.0.0.1:{self.port}", TOKEN)

    async def _serve(self, reader, writer) -> None:
        self._open.add(writer)
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                first, *lines = head.split("\r\n")
                method, path, _ = first.split(" ")
                headers = {k.lower(): v for k, _, v in (x.partition(": ") for x in lines if x)}
                body = await reader.readexactly(int(headers.get("content-length", 0)))
                if not self.answering:
                    await asyncio.sleep(3600)
                if headers.get("authorization") != f"Bearer {self.token}":
                    self._reply(writer, 401, {"error": "unauthorized"})
                elif path == "/v1/voice/turns" and method == "POST":
                    self.asked.append(json.loads(body))
                    self.accepts.append(headers.get("accept", ""))
                    self.identities.append(headers.get("x-identity-token"))
                    if not await self._turn(reader, writer):
                        return
                elif path == "/v1/events":
                    await self._events(writer, headers.get("last-event-id"))
                    return
                elif path.startswith("/v1/reminders/"):
                    line = self.due.pop(path.split("/")[3], None)
                    self._reply(writer, 200 if line else 409, {
                        "sentences": [{"text": line, "decision": "pass", "category": "ok"}],
                        "notificationId": f"n-{path.split('/')[3]}",
                        "policyVersion": "v"} if line else {"error": "conflict"})
                elif path.startswith("/v1/notifications/") and path.endswith("/line"):
                    line = self.notices.pop(path.split("/")[3], None)
                    self._reply(writer, 200 if line else 409, {
                        "sentences": [{"text": line, "decision": "pass", "category": "ok"}], "listen": self.listen,
                        "notificationId": path.split("/")[3]} if line else {"error": "conflict"})
                elif method == "DELETE" and path.startswith("/v1/voice/drafts/"):
                    self.withdrawn.append(path.removeprefix("/v1/voice/drafts/"))
                    self._reply(writer, 200, {"stopped": True})
                elif path.startswith("/v1/voice/sessions/"):
                    self.over.append((path.split("/")[4], json.loads(body)["how"]))
                    self._reply(writer, 200, {"kept": True})
                elif path == "/v1/computers/health":
                    self.health += json.loads(body)["lines"]
                    self._reply(writer, 200, {"kept": True})
                elif path.startswith("/v1/voice/"):
                    given = json.loads(body)
                    if path.endswith("/heard"):
                        self.heard.append(given | {"turnId": path.split("/")[4]})
                    else:
                        self.drafts.append(given["text"])
                        self.numbered.append((given["utteranceId"], given["revision"]))
                    self._reply(writer, 200, {})
                elif path.endswith("/receipts"):
                    if self.receipt_status == 200:
                        self.receipts.append((path.split("/")[3], json.loads(body)))
                    self._reply(writer, self.receipt_status, {})
                elif path == "/v1/assistant/profile":
                    self._reply(writer, 200, {"assistant": self.assistant})
                else:
                    self.checks += 1
                    self._reply(writer, 200, {"mode": "personal"})
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._open.discard(writer)
            writer.close()

    @staticmethod
    def _reply(writer, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
                     f"Content-Length: {len(data)}\r\n\r\n".encode() + data)

    async def _events(self, writer, last: str | None) -> None:
        """An event {"drop": True} ends the connection after it."""
        self.resumed.append(last)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n: ping\n\n")
        n = int(last or 0)
        while True:
            while n < len(self.happened):
                event = self.happened[n]
                n += 1
                writer.write(f"id: {n}\nevent: {event['event']}\n"
                             f"data: {json.dumps(event['data'])}\n\n".encode())
                await writer.drain()
                if event.get("drop"):
                    return
            await asyncio.sleep(0.01)

    async def _turn(self, reader, writer) -> bool:
        if self.status != 200:
            self._reply(writer, self.status, {"error": "x", "detail": "internal words"})
            return True
        steps = self.turns.pop(0) if self.turns else says("Fine.")
        if self.plain:
            events = [s for s in steps if isinstance(s, dict)]
            self._reply(writer, 200, {
                "sentences": [e["data"] for e in events if e["event"] == "sentence"],
                "policyVersion": "v"})
            return True
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\n"
                     + (b"X-Voice-Session: engine-session\r\n" if self.names_session else b"")
                     + b"Transfer-Encoding: chunked\r\n\r\n")
        gone = asyncio.ensure_future(reader.read(1))
        try:
            for step in steps:
                if step == "drop":
                    writer.transport.abort()
                    return False
                pause = 3600 if step == "hang" else step if isinstance(step, (int, float)) else 0
                if pause and (await asyncio.wait({gone}, timeout=pause))[0]:
                    self.dropped += 1
                    return False
                if isinstance(step, dict):
                    data = (f": keep\n\nevent: {step['event']}\n"
                            f"data: {json.dumps(step['data'])}\n\n").encode()
                    writer.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                    await writer.drain()
            writer.write(b"0\r\n\r\n")
            await writer.drain()
        finally:
            gone.cancel()
        return False                        # one turn a connection: `gone` may have read a byte
