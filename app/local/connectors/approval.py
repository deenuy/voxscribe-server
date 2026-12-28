"""A tool that its server changed, shown to the person and approved by them (VOX-TLS-022 item 8, migration 040).

    Approvals.for_app(app)
        .digests(connector)             the versions the owner approved, by the server's name of the tool
        .keep(connector, listed)        remember the approved versions, so that a later change can be shown
        .approve(connector, tool, ...)  this version, and no other. The digest has to be the one that was shown
    changes(before, now)                what differs, line by line, for a person to read

The protection stays as it was: name, description and both schemas are compared by digest, and one letter counts. What is
new is who can say yes, and to what: the person, to the version they were shown. A tool that no longer says that it only
reads cannot be approved here, since the engine's record of it says that it does.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.connectors.catalog import ConnectorTool, definition_digest

OWNER, RELEASE = "owner", "release"
NOT_READ_ONLY, ANOTHER_VERSION = "not_read_only", "another_version"
MOST_LINES, MOST_CHARS = 60, 2_000


class NotApproved(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Change:
    where: str                  # "description", "answer: documents: matched_by"
    before: str | None          # None: it is new
    now: str | None             # None: it is gone


def only_reads(definition: Mapping[str, Any]) -> bool:
    notes = definition.get("annotations") or {}
    return notes.get("readOnlyHint") is True and notes.get("destructiveHint") is not True


def kept(definition: Mapping[str, Any]) -> dict[str, Any]:
    """The parts of a definition that the digest is made of."""
    return {k: definition.get(k) for k in ("name", "description", "inputSchema", "outputSchema")}


_NAMES = {"inputSchema": "question", "outputSchema": "answer"}


def _lines(value: Any, path: tuple[str, ...] = ()) -> dict[tuple[str, ...], str]:
    """Every value of a definition by where it stands."""
    if isinstance(value, Mapping):
        return {k: v for key in value for k, v in _lines(value[key], (*path, str(key))).items()}
    if isinstance(value, list) and any(isinstance(v, Mapping | list) for v in value):
        return {k: v for n, item in enumerate(value) for k, v in _lines(item, (*path, str(n + 1))).items()}
    text = ", ".join(map(str, value)) if isinstance(value, list) else "" if value is None else str(value)
    return {path: text[:MOST_CHARS]}


def _where(path: tuple[str, ...]) -> str:
    said = [_NAMES.get(p, p) for p in path if p not in ("properties", "items", "$defs", "anyOf", "description")]
    return ": ".join(said) or "description"


def changes(before: Mapping[str, Any], now: Mapping[str, Any]) -> list[Change]:
    old, new = _lines(kept(before)), _lines(kept(now))
    paths = [p for p in {**old, **new} if old.get(p) != new.get(p)]
    return [Change(_where(p), old.get(p), new.get(p)) for p in paths[:MOST_LINES]]


class Approvals:
    def __init__(self, app) -> None:
        self._app = app

    @classmethod
    def for_app(cls, app) -> Approvals:
        return cls(app)

    async def _rows(self, sql: str, params: tuple) -> list[tuple]:
        async with self._app.state.store.pool.connection() as conn:
            return await (await conn.execute(sql, params)).fetchall()

    async def digests(self, connector: str) -> dict[str, frozenset[str]]:
        found: dict[str, set[str]] = {}
        for remote, digest in await self._rows(
                "SELECT remote, digest FROM tool_definitions WHERE connector = %s AND approved_by = %s", (connector, OWNER)):
            found.setdefault(remote, set()).add(digest)
        return {remote: frozenset(d) for remote, d in found.items()}

    async def last(self, connector: str, remote: str) -> dict[str, Any] | None:
        """The version that was approved last, when its words were kept."""
        rows = await self._rows("SELECT definition FROM tool_definitions WHERE connector = %s AND remote = %s ORDER BY approved_at DESC LIMIT 1",
                                (connector, remote))
        return rows[0][0] if rows else None

    async def keep(self, connector: str, listed: Iterable[Mapping[str, Any]]) -> None:
        for definition in listed:
            await self._write(connector, definition, RELEASE)

    async def approve(self, connector: str, tool: ConnectorTool, definition: Mapping[str, Any], digest: str) -> None:
        if definition_digest(definition) != digest:
            raise NotApproved(ANOTHER_VERSION)              # it changed again since it was shown
        if not only_reads(definition):
            raise NotApproved(NOT_READ_ONLY)
        await self._write(connector, definition, OWNER)

    async def _write(self, connector: str, definition: Mapping[str, Any], by: str) -> None:
        async with self._app.state.store.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO tool_definitions (tenant, connector, remote, digest, definition, approved_by) VALUES (%s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (connector, remote, digest) DO UPDATE SET approved_by = EXCLUDED.approved_by, approved_at = now()"
                " WHERE tool_definitions.approved_by = 'release' AND EXCLUDED.approved_by = 'owner'",
                (tenancy.current_tenant(), connector, definition["name"], definition_digest(definition), Jsonb(kept(definition)), by))
            await conn.commit()
