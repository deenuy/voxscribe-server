"""Which tool server serves which tool, and what the engine approved (VOX-TLS-022).

Configured in code for the first-party servers. A tool's own record (summary, arguments, side effect,
network class, labels, scripted lines) is in app/local/tools/builtin.py, written by the engine; this
module says which connector serves it, under which name, and the digest of the definition that was
approved. A server's word about itself is used for one thing only: to check it against that digest.

  - a tool the server lists and this catalog does not name is never offered
  - a tool that is missing, or whose name, description or schema differs from the approved
    digest, is disabled with a reason until the digest here is changed by a person

The digests are of the servers in this repository under the locked dependencies.
tests/connectors/test_catalog.py starts each server and fails when one no longer matches.

Pure: no I/O. Third-party servers are not supported here yet: one would also need a pinned version and
the digest of its package (VOX-TLS-022 item 1).
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.local.tools import builtin, calc

TOOL_MISSING, TOOL_CHANGED = "tool_missing", "tool_changed"


@dataclass(frozen=True)
class ConnectorTool:
    name: str                        # the engine's record
    remote: str                      # what the server calls it
    digest: str                      # definition_digest() of the approved definition
    as_text: bool = False            # the whole answer as bounded text, for a model to read
    timeout_ms: int | None = None    # None: the record's


@dataclass(frozen=True)
class Connector:
    name: str
    module: str                      # run as `python -m <module>`
    tools: tuple[ConnectorTool, ...]
    env: tuple[str, ...] = ()        # the only variables the process is given; all are needed
    needs_secret: bool = False       # one of them is a secret, so somebody has to set it up
    exit_reasons: Mapping[int, str] = field(default_factory=dict)
    errors: Mapping[str, str] = field(default_factory=dict)      # a tool error's last words -> code


CONNECTORS: tuple[Connector, ...] = (
    Connector("calculator", "app.local.connectors.servers.calc_server", (
        # The record's 200 ms is for a voice turn, in the engine. Here the server may have to start.
        ConnectorTool(builtin.CALC, "evaluate", "f73cef1a092180b640072bd5514a1a3d811a10c3b044665a9ded45957927848c",
                      timeout_ms=8_000),),
        errors={c: c for c in (calc.INVALID, calc.DIVISION_BY_ZERO, calc.OUT_OF_RANGE)}),
    Connector("weather", "app.local.connectors.servers.weather_server", (
        ConnectorTool(builtin.WEATHER, "forecast", "339c3390a92479b2103ff68e6453e5aa87b61be82960fd35734646dd74f07730"),),
        env=("VOXSCRIBE_WEATHER_PROVIDER",), exit_reasons={2: "unknown_provider"},
        errors={c: c for c in ("no_such_place", "unreachable", "provider_refused", "bad_answer",
                               "too_large")}),
    Connector("books", "app.local.connectors.servers.books_server", (
        ConnectorTool(builtin.BOOKS_OVERVIEW, "library_overview", "a52e0b35b66831fc54784ec72adee16cde44985f8f6cd2f0d8f8db7904f9ffbf", True),
        ConnectorTool(builtin.BOOKS_FIND, "find_books", "86a575c74ad91cfa6119cce625bd745bdf621dfaad75c732adc51fc6801285b2", True),
        ConnectorTool(builtin.BOOKS_DETAILS, "get_book", "c586977073f00f922dc88e0942b099a47b7c881accc87fdf53b401ded756ddcb", True),
        ConnectorTool(builtin.BOOKS_PASSAGES, "search_passages", "31fe5eb25548821195cacff5ec5944bf7f6eb68409d65d5dbd6e4e81770a3b06", True),
        ConnectorTool(builtin.BOOKS_PAGE, "read_page", "9014fb438dd9f6414482f933e4ade7291b2db3fd09c9a1005950b05152b83286", True)),
        env=("VOXSCRIBE_BOOKS_DATABASE_URL",), needs_secret=True,
        exit_reasons={3: "unsafe_role", 4: "unreachable"},
        errors={"The book library cannot be reached right now.": "unreachable",
                "There is no such book or page in the library.": "not_found",
                "That search took too long. Try a more specific question.": "too_slow"}),
)

ENV_NAMES: tuple[str, ...] = tuple(name for c in CONNECTORS for name in c.env)


def definition_digest(tool: Mapping[str, Any]) -> str:
    """The digest of a tool as its server lists it: everything that says what it is."""
    known = {k: tool.get(k) for k in ("name", "description", "inputSchema", "outputSchema")}
    text = json.dumps(known, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def problem(tool: ConnectorTool, listed: Mapping[str, Mapping[str, Any]]) -> str | None:
    """Why `tool` may not be used with the server that listed `listed` (by name); None when it may."""
    found = listed.get(tool.remote)
    if found is None:
        return TOOL_MISSING
    return None if definition_digest(found) == tool.digest else TOOL_CHANGED
