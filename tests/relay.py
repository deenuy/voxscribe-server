"""A stretch of network between a client and an engine, which a test can take away and give back.

`cut()` is what happened on a real evening: the engine's side closes every connection, and the client hears nothing of it. What it
sends is swallowed, and a new connection leads nowhere. `cut(seen=True)` is the client's own network going: its connections break
and no new one can be made. After `back()` new connections work. Those from before stay dead."""
from __future__ import annotations

import asyncio
import contextlib


class Relay:
    def __init__(self, port: int) -> None:
        self._to, self.port = port, 0
        self._away = False
        self._server: asyncio.Server | None = None
        self._pairs: list[tuple[asyncio.StreamWriter, asyncio.StreamWriter | None]] = []
        self._jobs: set[asyncio.Task] = set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def __aenter__(self) -> Relay:
        await self._listen()
        return self

    async def __aexit__(self, *_exc) -> None:
        self._server.close()
        self._break()
        for job in list(self._jobs):
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)

    async def _listen(self) -> None:
        self._server = await asyncio.start_server(self._take, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    def _break(self) -> None:
        for pair in self._pairs:
            for writer in pair:
                if writer is not None:
                    writer.transport.abort()
        self._pairs.clear()

    async def cut(self, *, seen: bool = False) -> None:
        self._away = True
        if seen:
            self._server.close()
            self._break()
            return
        for _client, engine in self._pairs:
            if engine is not None:
                engine.transport.abort()

    async def back(self) -> None:
        self._away = False
        if not self._server.is_serving():
            await self._listen()

    async def _take(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._jobs.add(asyncio.current_task())
        if self._away:
            self._pairs.append((writer, None))
            await self._swallow(reader)
            return
        there, out = await asyncio.open_connection("127.0.0.1", self._to)
        self._pairs.append((writer, out))
        dead = [False]
        await asyncio.gather(self._pump(reader, out, dead), self._pump(there, writer, dead), return_exceptions=True)

    async def _pump(self, reader, writer, dead: list[bool]) -> None:
        """Bytes one way. A connection that lived through a cut carries nothing any more, and nobody is told."""
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            while data := await reader.read(65536):
                dead[0] = dead[0] or self._away
                if not dead[0]:
                    writer.write(data)
                    await writer.drain()
        if not (dead[0] or self._away):
            writer.close()

    @staticmethod
    async def _swallow(reader) -> None:
        with contextlib.suppress(ConnectionError):
            while await reader.read(65536):
                pass
