"""One conversation with one tool server over its standard input and output (VOX-TLS-022).

    async with open_session(command, env=..., cwd=...) as session:
        await session.list_tools()          {name: definition}
        await session.call("evaluate", {...})

The MCP SDK speaks the protocol; the process is started here and not by the SDK, for two reasons. The
SDK adds HOME, PATH, USER and others to every server's environment: here the process gets the variables
it is passed and no more. And the SDK reads a line of any length: here a message past a limit ends
the process.

No sampling, elicitation or roots callback is given, so the SDK declares none of them and refuses a
request for one. The server's error output is thrown away and the SDK's own loggers are silenced, since
either can quote an argument, a result or a description.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any

import anyio
from mcp import Client
from mcp.shared.message import SessionMessage
from mcp_types import jsonrpc_message_adapter

MAX_MESSAGE_BYTES = 1024 * 1024
STOP_GRACE_S = 1.0

for _name in ("mcp", "client"):          # the SDK's logger names
    logging.getLogger(_name).setLevel(logging.CRITICAL + 1)


class ServerProcess:
    """The process and its pipes, as an MCP transport."""

    def __init__(self, command: Sequence[str], env: Mapping[str, str], cwd: str,
                 max_bytes: int) -> None:
        self._command, self._env, self._cwd = list(command), dict(env), cwd
        self._max_bytes = max_bytes
        self._proc: asyncio.subprocess.Process | None = None
        self._pumps: list[asyncio.Task] = []
        self.too_large = False
        self.ended = asyncio.Event()     # its output ended: it exited or said too much

    @property
    def exit_code(self) -> int | None:
        return self._proc.returncode if self._proc is not None else None

    async def __aenter__(self):
        self._proc = await asyncio.create_subprocess_exec(
            *self._command, env=self._env, cwd=self._cwd, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=self._max_bytes, start_new_session=True)
        incoming, read = anyio.create_memory_object_stream[SessionMessage | Exception](0)
        write, outgoing = anyio.create_memory_object_stream[SessionMessage](0)
        self._pumps = [asyncio.create_task(self._read(incoming)),
                       asyncio.create_task(self._write(outgoing, incoming))]
        return read, write

    async def __aexit__(self, *_exc) -> None:
        with anyio.CancelScope(shield=True):
            for pump in self._pumps:
                pump.cancel()
            await asyncio.gather(*self._pumps, return_exceptions=True)
            await self._stop()

    async def _read(self, incoming) -> None:
        try:
            async with incoming:
                while line := await self._proc.stdout.readline():
                    try:
                        message = jsonrpc_message_adapter.validate_json(line, by_name=False)
                    except ValueError:
                        continue          # not a message: a server that prints is ignored
                    await incoming.send(SessionMessage(message))
        except ValueError:                # asyncio's word for a line past the limit
            self.too_large = True
        except (anyio.BrokenResourceError, anyio.ClosedResourceError):
            pass
        finally:
            self.ended.set()

    async def _write(self, outgoing, incoming) -> None:
        try:
            async with outgoing:
                async for message in outgoing:
                    self._proc.stdin.write(message.message.model_dump_json(
                        by_alias=True, exclude_unset=True).encode() + b"\n")
                    await self._proc.stdin.drain()
        except (ConnectionError, RuntimeError):
            await incoming.aclose()       # the waiting request ends now instead of at its limit

    async def _stop(self) -> None:
        """Close its input, then ask, then insist; and never leave without its exit status."""
        proc = self._proc
        if proc is None:
            return
        with contextlib.suppress(Exception):
            proc.stdin.close()
        for sig in (None, signal.SIGTERM, signal.SIGKILL):
            if sig is not None:
                # The whole group: a child the server started goes with it.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, sig)
            with contextlib.suppress(TimeoutError):
                await _exited(proc, STOP_GRACE_S)
                break
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)       # anything it left behind
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            transport.close()             # a pipe that nobody reads would keep it open


async def _exited(proc: asyncio.subprocess.Process, within: float) -> None:
    """Wait for the exit status itself: proc.wait() also waits for pipes a child may still hold."""
    async with asyncio.timeout(within):
        while proc.returncode is None:
            await asyncio.sleep(0.01)


class Session:
    def __init__(self, client: Client, process: ServerProcess) -> None:
        self._client, self.process = client, process

    async def list_tools(self) -> dict[str, dict[str, Any]]:
        """The server's tools by name, as it lists them. The first page only: a first-party server
        has one, and a tool past it counts as missing."""
        listed = await self._client.list_tools()
        return {t.name: t.model_dump(by_alias=True, exclude_none=True, mode="json")
                for t in listed.tools}

    async def call(self, tool: str, arguments: Mapping[str, Any]) -> tuple[bool, Any, str]:
        """(failed, structured content or None, text content)."""
        result = await self._client.call_tool(tool, dict(arguments))
        text = "\n".join(t for part in result.content
                         if isinstance(t := getattr(part, "text", None), str))
        return bool(result.is_error), result.structured_content, text


@asynccontextmanager
async def open_session(command: Sequence[str], *, env: Mapping[str, str], cwd: str,
                       max_bytes: int = MAX_MESSAGE_BYTES) -> AsyncIterator[Session]:
    """Start the server and shake hands. Leaving the block stops the process, whatever happened.

    `process` on the raised error says how it ended, when the server did not get as far."""
    process = ServerProcess(command, env, cwd, max_bytes)
    try:
        async with Client(process, mode="legacy", cache=None, validate_tool_results=False) as client:
            yield Session(client, process)
    except Exception as exc:
        exc.process = process
        raise
