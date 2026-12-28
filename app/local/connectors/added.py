"""MCP servers the person adds themselves (VOX-TLS-027, migration 038).

    look(app, address, token)              what the server offers, before anything is stored
    AddedConnectors.for_app(app)           .all() .one(id) .add(...) .change(...) .remove(id) .check(id)
    call(app, id, tool, arguments, ctx)    one call, through the tool runtime like any other

The rules:
  - An address is https on the public internet, or http on the engine's own computer. A name that leads to a private
    network is refused, so nobody can use the engine to look around in it.
  - Nothing a server says about itself reaches a model or a log. The person reads it, as plain text, and ticks the tools.
  - A tool is held to the definition that was ticked. When its server changes it, it is not called until the person has
    looked again.
  - A key goes into the encrypted store and from there only into the authorization header of this server.
  - What comes back is text from outside, wherever it is shown or used.
  - Programs are not run: a server that has to be installed is not added here.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import uuid
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from app.local import connector_secrets as secrets
from app.local import tenancy
from app.local.connectors.catalog import definition_digest
from app.local.observability import trace as traces
from app.local.tools import builtin, runtime
from app.local.tools.network import network_decision
from app.local.tools.runtime import CallContext, ToolFailed, ToolOutcome, ToolResult

log = logging.getLogger("app.local.connectors.added")

MOST = 30                       # connectors of one person
MOST_TOOLS = 100                # of one server
LOOK_S = 12.0
SUMMARY_CHARS, SCHEMA_CHARS = 600, 20_000
TOOL_CHANGED, TOOL_MISSING, NOT_ENABLED = "tool_changed", "tool_missing", "not_enabled"


class NotAdded(Exception):
    """Why a server is not added or not reached: a code, never its words."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class AddedTool:
    name: str
    digest: str
    summary: str                # the server's words, for the person only
    schema: dict[str, Any]
    reads_only: bool            # the server says so; nobody has checked it
    enabled: bool = False       # the assistant may use it


@dataclass(frozen=True)
class Added:
    id: str
    title: str
    address: str
    tools: tuple[AddedTool, ...]
    reason: str | None
    checked_at: datetime
    added_at: datetime

    @property
    def host(self) -> str:
        return urlsplit(self.address).netloc

    @property
    def local(self) -> bool:
        return urlsplit(self.address).scheme == "http"


def secret_name(connector_id: str) -> str:
    return f"added:{connector_id}"


# ── addresses and visits ─────────────────────────────────────────────────────


async def checked_address(address: str) -> str:
    """The address when it may be visited; NotAdded(bad_address or private_address) when not."""
    try:
        parts = urlsplit(address.strip())
        port = parts.port
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or len(address) > 500):
            raise NotAdded("bad_address")
        found = await asyncio.get_running_loop().getaddrinfo(parts.hostname, port or (443 if parts.scheme == "https" else 80),
                                                             type=socket.SOCK_STREAM)
    except OSError:
        raise NotAdded("not_found") from None
    except ValueError:
        raise NotAdded("bad_address") from None
    ips = {ip_address(info[4][0]) for info in found}
    if parts.scheme == "http" and not all(ip.is_loopback for ip in ips):
        raise NotAdded("needs_https")
    if parts.scheme == "https" and not all(ip.is_global for ip in ips):
        raise NotAdded("private_address")
    return address.strip()


@asynccontextmanager
async def _visit(address: str, token: str | None):
    from app.local.connectors.client import open_hosted, open_service

    address = await checked_address(address)
    try:
        async with (open_service(address, token) if address.startswith("http://") else open_hosted(address, token)) as session:
            yield session
    except NotAdded:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever a server did, it did not answer
        problem = getattr(getattr(exc, "process", None), "problem", None)
        log.info("added connectors: a visit failed reason=%s error=%s", problem or "none", type(exc).__name__)
        raise NotAdded(problem or "unreachable") from None


def _tools(listed: Mapping[str, Mapping[str, Any]]) -> tuple[AddedTool, ...]:
    out = []
    for name, tool in list(listed.items())[:MOST_TOOLS]:
        schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
        if not re.fullmatch(r"[\w.\-/]{1,128}", name) or len(json.dumps(schema)) > SCHEMA_CHARS:
            continue
        notes = tool.get("annotations") or {}
        out.append(AddedTool(name, definition_digest(tool), " ".join(str(tool.get("description") or "").split())[:SUMMARY_CHARS], schema,
                             notes.get("readOnlyHint") is True and notes.get("destructiveHint") is not True))
    return tuple(out)


async def _allowed(app, address: str) -> None:
    if address.startswith("https://") and not (decision := await network_decision(app)).allowed:
        raise NotAdded(decision.reason)


async def look(app, address: str, token: str | None = None) -> tuple[AddedTool, ...]:
    await _allowed(app, address)
    try:
        async with asyncio.timeout(LOOK_S), _visit(address, token) as session:
            found = _tools(await session.list_tools())
    except TimeoutError:
        raise NotAdded("timeout") from None
    if not found:
        raise NotAdded("no_tools")
    return found


# ── the store ────────────────────────────────────────────────────────────────

_COLUMNS = "id::text, title, address, tools, reason, checked_at, added_at"


def _row(row) -> Added:
    return Added(row[0], row[1], row[2], tuple(AddedTool(**t) for t in row[3]), *row[4:])


def _json(tools: Sequence[AddedTool]) -> Jsonb:
    return Jsonb([vars(t) for t in tools])


def _uuid(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


class AddedConnectors:
    def __init__(self, app) -> None:
        self._app = app

    @classmethod
    def for_app(cls, app) -> AddedConnectors:
        return cls(app)

    @property
    def _pool(self):
        return self._app.state.store.pool

    async def all(self) -> list[Added]:
        async with self._pool.connection() as conn:
            return [_row(r) for r in await (await conn.execute(f"SELECT {_COLUMNS} FROM added_connectors ORDER BY lower(title)")).fetchall()]

    async def one(self, connector_id: str) -> Added | None:
        if (key := _uuid(connector_id)) is None:
            return None
        async with self._pool.connection() as conn:
            row = await (await conn.execute(f"SELECT {_COLUMNS} FROM added_connectors WHERE id = %s", (key,))).fetchone()
        return _row(row) if row is not None else None

    async def token(self, connector_id: str) -> str | None:
        try:
            found = await secrets.read_secret(self._app, secret_name(connector_id))
        except secrets.SecretUnreadable:
            raise NotAdded("key_lost") from None
        except secrets.KeychainUnavailable as exc:
            raise NotAdded(exc.reason) from None
        return found.secret if found is not None else None

    async def add(self, *, title: str, address: str, token: str | None, enabled: Sequence[str]) -> Added:
        """The server is asked again, so what is stored is what it offers now."""
        title = " ".join(title.split())
        if not title:
            raise NotAdded("title_missing")
        tools = tuple(AddedTool(**{**vars(t), "enabled": t.name in set(enabled)}) for t in await look(self._app, address, token))
        connector_id = str(uuid.uuid4())
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || '.added_connectors', 0))")
            if (await (await conn.execute("SELECT count(*) FROM added_connectors")).fetchone())[0] >= MOST:
                raise NotAdded("too_many")
            try:
                row = await (await conn.execute(
                    f"INSERT INTO added_connectors (id, tenant, title, address, tools) VALUES (%s, %s, %s, %s, %s) RETURNING {_COLUMNS}",
                    (connector_id, tenancy.current_tenant(), title, address.strip(), _json(tools)))).fetchone()
            except UniqueViolation:
                raise NotAdded("already_there") from None
            if token:
                try:
                    await secrets.put(conn, self._app.state.secret_keys, secret_name(connector_id), secrets.Credential(token, None))
                except secrets.KeychainUnavailable as exc:
                    raise NotAdded(exc.reason) from None
        log.info("added connectors: added id=%s tools=%d with_key=%s", connector_id, len(tools), bool(token))
        return _row(row)

    async def change(self, connector_id: str, *, title: str | None = None, enabled: Sequence[str] | None = None) -> Added | None:
        """Another name, or other tools for the assistant. The tools are approved as the server defines them now."""
        if (there := await self.one(connector_id)) is None:
            return None
        tools = there.tools
        if enabled is not None:
            wanted = set(enabled)
            tools = tuple(AddedTool(**{**vars(t), "enabled": t.name in wanted})
                          for t in await look(self._app, there.address, await self.token(there.id)))
        async with self._pool.connection() as conn:
            row = await (await conn.execute(
                f"UPDATE added_connectors SET title = %s, tools = %s, reason = NULL, checked_at = now() WHERE id = %s RETURNING {_COLUMNS}",
                (" ".join((title or there.title).split())[:60] or there.title, _json(tools), there.id))).fetchone()
            await conn.commit()
        return _row(row) if row is not None else None

    async def remove(self, connector_id: str) -> bool:
        if (key := _uuid(connector_id)) is None:
            return False
        async with self._pool.connection() as conn, conn.transaction():
            await secrets.delete(conn, secret_name(key))
            return (await conn.execute("DELETE FROM added_connectors WHERE id = %s", (key,))).rowcount == 1

    async def note(self, connector_id: str, reason: str | None) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("UPDATE added_connectors SET reason = %s, checked_at = now() WHERE id = %s", (reason, connector_id))
            await conn.commit()

    async def check(self, connector_id: str) -> str | None:
        """Why it does not work now, or None. A tool that changed counts: it waits for the person."""
        if (there := await self.one(connector_id)) is None:
            return TOOL_MISSING
        try:
            now = {t.name: t.digest for t in await look(self._app, there.address, await self.token(there.id))}
            used = [t for t in there.tools if t.enabled]
            why = (TOOL_MISSING if any(t.name not in now for t in used)
                   else TOOL_CHANGED if any(now[t.name] != t.digest for t in used) else None)
        except NotAdded as exc:
            why = exc.code
        await self.note(there.id, why)
        return why


# ── a call ───────────────────────────────────────────────────────────────────


async def call(app, connector_id: str, tool: str, arguments: Mapping[str, Any], ctx: CallContext, *, by_person: bool = False) -> ToolOutcome:
    """`by_person`: they pressed the button for this tool themselves, so it need not be one the assistant may use."""
    store = AddedConnectors.for_app(app)
    there = await store.one(connector_id)

    async def execute(args: dict) -> ToolResult:
        if there is None:
            raise ToolFailed(TOOL_MISSING)
        known = next((t for t in there.tools if t.name == tool), None)
        if known is None:
            raise ToolFailed(TOOL_MISSING)
        if not (known.enabled or by_person):
            raise ToolFailed(NOT_ENABLED)
        began, how = traces.now_ms(), "ok"
        try:
            await _allowed(app, there.address)
            async with _visit(there.address, await store.token(there.id)) as session:
                # Said after the visit: an error raised in here would be taken for the server's.
                listed = (await session.list_tools()).get(tool)
                wrong = TOOL_MISSING if listed is None else TOOL_CHANGED if definition_digest(listed) != known.digest else None
                failed, structured, text = (await session.call(tool, json.loads(args["arguments"])) if wrong is None
                                            else (True, None, ""))
            if wrong is not None:
                raise NotAdded(wrong)
        except NotAdded as exc:
            how = exc.code
            await store.note(there.id, exc.code)
            raise ToolFailed(exc.code) from None
        finally:
            if (trace := traces.current()) is not None:
                trace.add("connector", name="added", since_ms=began, status=how, connector="added")
        if there.reason is not None:
            await store.note(there.id, None)
        text = text or (json.dumps(structured, ensure_ascii=False) if structured is not None else "")
        if failed:
            raise ToolFailed("tool_error")
        return ToolResult(fields={"text": text[:builtin.MAX_ADDED_TEXT], "result_count": 1 if text.strip() else 0})

    return await runtime.call(app, builtin.ADDED_CALL, {"connector": connector_id[:64], "tool": tool[:128],
                                                       "arguments": json.dumps(dict(arguments), ensure_ascii=False)}, ctx, execute, connector="added")
