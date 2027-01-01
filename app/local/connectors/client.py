"""One conversation with one tool server (VOX-TLS-022).

    async with open_session(command, env=..., cwd=...) as session:       a process of the engine's own
    async with open_service(address, credential) as session:             a service on this machine
    async with open_hosted(address) as session:                          a server somebody runs on the internet
        await session.list_tools()          {name: definition}
        await session.call("evaluate", {...})

The MCP SDK speaks the protocol; the process is started here and not by the SDK, for two reasons. The
SDK adds HOME, PATH, USER and others to every server's environment: here the process gets the variables
it is passed and no more. And the SDK reads a line of any length: here a message past a limit ends
the process.

A service is reached over streamable HTTP, on a loopback address only. The name is resolved and checked
before each connection, and the connection goes to the address that was checked. The credential is in the
authorization header and nowhere else. A redirect is not followed, no origin header is sent, no proxy is
used, and an answer past the size limit ends the visit.

A hosted server is reached over https, at an address written in the engine's code or one that the person
added and added.py has checked, never one a model or a page gave. The same rules hold: no redirect, no
proxy, a bound on the answer. Nothing in the request names the person or this device.

No sampling, elicitation or roots callback is given, so the SDK declares none of them and refuses a
request for one. The server's error output is thrown away and the SDK's own loggers are silenced, since
either can quote an argument, a result or a description.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import SessionMessage
from mcp_types import jsonrpc_message_adapter

from app.local.egress import gate
from app.local.egress.words import address as address_of

MAX_MESSAGE_BYTES = 1024 * 1024
STOP_GRACE_S = 1.0

for _name in ("mcp", "client", "httpx2", "httpcore2"):      # the SDK's logger names, and its HTTP client's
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


class ServiceLink(httpx2.AsyncBaseTransport):
    """The HTTP side of one visit to a service. `problem` is why it ended, as a code."""

    _STATUS = {401: "credential_refused", 403: "refused", 404: "wrong_address", 421: "wrong_address",
               429: "too_many_calls"}
    _GOODBYE_S = 1.0

    def __init__(self, credential: str | None, host: str, max_bytes: int, header: str = "authorization", kind: str | None = None) -> None:
        self._kind = kind                     # None: it is on this machine, and nothing leaves
        self._credential, self._host, self._max_bytes, self._header = credential, host, max_bytes, header
        self._inner = httpx2.AsyncHTTPTransport(retries=0, trust_env=False)
        self.problem: str | None = None

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":           # a stream of notifications, which nobody here reads
            return httpx2.Response(405, request=request)
        request.headers["host"] = self._host
        if self._credential is not None:
            request.headers[self._header] = f"Bearer {self._credential}" if self._header == "authorization" else self._credential
        request.headers["accept-encoding"] = "identity"
        if request.method != "POST":          # leaving: it may not keep anyone waiting
            try:
                async with asyncio.timeout(self._GOODBYE_S):
                    return await self._inner.handle_async_request(request)
            except (TimeoutError, httpx2.HTTPError):
                return httpx2.Response(204, request=request)
        try:
            response = await self._out(request)
        except httpx2.ConnectError:
            raise self._stop("not_running", request) from None
        status = response.status_code
        problem = ("redirected" if 300 <= status < 400
                   else self._STATUS.get(status, "stopped_answering" if status >= 500 else "bad_answer")
                   if status >= 400 else None)
        if problem is None and response.headers.get("content-encoding", "identity") != "identity":
            problem = "bad_answer"            # compressed: its real size is not known before it is read
        if problem is not None:
            await response.aclose()           # what it says about the refusal is not read
            raise self._stop(problem, request)
        response.stream = _Bounded(response.stream, self, request)
        return response

    async def _out(self, request: httpx2.Request) -> httpx2.Response:
        if self._kind is None or (said := _said(await request.aread())) is None:
            return await self._inner.handle_async_request(request)
        try:
            async with gate.going_out(self._kind, to=self._host, text=said, at=address_of(str(request.url)), method=request.method, secrets=(self._credential or "",)) as row:
                response = await self._inner.handle_async_request(request)
                row.status = response.status_code
                return response
        except gate.NotRecorded as exc:
            raise self._stop(exc.code, request) from None

    def _stop(self, problem: str, request: httpx2.Request) -> httpx2.RequestError:
        self.problem = self.problem or problem
        return httpx2.RequestError(problem, request=request)

    async def aclose(self) -> None:
        await self._inner.aclose()


_WORDLESS = frozenset({"notifications/initialized", "tools/list", "ping"})


def _said(body: bytes) -> str | None:
    """The message as it is sent. None for the fixed ones that follow the opening of every visit: the opening has its row, and they say nothing more."""
    text = body.decode("utf-8", "replace")
    try:
        message = json.loads(text)
    except ValueError:
        return text
    return None if isinstance(message, dict) and message.get("method") in _WORDLESS else text


class _Bounded(httpx2.AsyncByteStream):
    def __init__(self, stream, link: ServiceLink, request: httpx2.Request) -> None:
        self._stream, self._link, self._request, self._seen = stream, link, request, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for part in self._stream:
            self._seen += len(part)
            if self._seen > self._link._max_bytes:
                raise self._link._stop("result_too_large", self._request)
            yield part

    async def aclose(self) -> None:
        await self._stream.aclose()


async def loopback(address: str) -> tuple[str, str] | None:
    """(the address with the name replaced by its loopback IP, the Host header), or None when it is not
    a plain http address on this machine."""
    try:
        parts = urlsplit(address)
        port = parts.port or 80
        if (parts.scheme != "http" or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.query or parts.fragment):
            return None
        found = await asyncio.get_running_loop().getaddrinfo(parts.hostname, port,
                                                             type=socket.SOCK_STREAM)
        ips = [ip_address(info[4][0]) for info in found]
    except (OSError, ValueError):
        return None
    if not ips or not all(ip.is_loopback for ip in ips):
        return None
    chosen = next((ip for ip in ips if ip.version == 4), ips[0])
    literal = str(chosen) if chosen.version == 4 else f"[{chosen}]"
    return f"http://{literal}:{port}{parts.path or '/'}", parts.netloc


class Session:
    def __init__(self, client: Client, process: ServerProcess | ServiceLink) -> None:
        self._client, self.process = client, process

    async def list_tools(self) -> dict[str, dict[str, Any]]:
        """The server's tools by name, as it lists them. The first page only: a first-party server
        has one, and a tool past it counts as missing."""
        listed = await self._client.list_tools()
        return {t.name: t.model_dump(by_alias=True, exclude_none=True, mode="json")
                for t in listed.tools}

    async def call(self, tool: str, arguments: Mapping[str, Any], *, meta: Mapping[str, str] | None = None) -> tuple[bool, Any, str]:
        """(failed, structured content or None, text content). `meta` goes beside the arguments, in the protocol's own place for it (_meta):
        a server that does not know it leaves it, and what a tool takes is not changed."""
        result = await self._client.call_tool(tool, dict(arguments), **({"meta": dict(meta)} if meta else {}))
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


@asynccontextmanager
async def open_service(address: str, credential: str | None, *,
                       max_bytes: int = MAX_MESSAGE_BYTES) -> AsyncIterator[Session]:
    """Shake hands with a service that is already running. `process.problem` on the session, or on the
    raised error, says why the visit ended."""
    where = await loopback(address)
    link = ServiceLink(credential, where[1] if where else "", max_bytes)
    try:
        if where is None:
            link.problem = "wrong_address"
            raise ValueError("not a loopback address")
        async with httpx2.AsyncClient(transport=link, trust_env=False, timeout=30.0) as http:
            transport = streamable_http_client(where[0], http_client=http)
            async with Client(transport, mode="legacy", cache=None, validate_tool_results=False) as client:
                yield Session(client, link)
    except Exception as exc:
        exc.process = link
        raise


@asynccontextmanager
async def open_hosted(address: str, credential: str | None = None, *, max_bytes: int = MAX_MESSAGE_BYTES, header: str = "authorization",
                      kind: str = gate.CONNECTOR) -> AsyncIterator[Session]:
    """Shake hands with a server on the internet, with a credential when it needs one. As open_service(). `header`: where the credential
    goes, for a server that wants a key in a header of its own."""
    parts = urlsplit(address)
    link = ServiceLink(credential, parts.netloc, max_bytes, header, kind)
    try:
        if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.query:
            link.problem = "wrong_address"
            raise ValueError("not an https address")
        async with httpx2.AsyncClient(transport=link, trust_env=False, timeout=30.0,
                                      headers={"user-agent": "mcp-client"}) as http:
            transport = streamable_http_client(address, http_client=http)
            async with Client(transport, mode="legacy", cache=None, validate_tool_results=False) as client:
                yield Session(client, link)
    except Exception as exc:
        exc.process = link
        raise
