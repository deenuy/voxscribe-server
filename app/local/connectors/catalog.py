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

A service that somebody else runs (Bookhound's connector) is approved the same way, from the definitions
its owner published. Its digests cannot be checked by a test here.

Pure: no I/O. Third-party servers are not supported here yet: one would also need a pinned version and
the digest of its package (VOX-TLS-022 item 1).
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.local.connectors import library
from app.local.tools import builtin, calc

TOOL_MISSING, TOOL_CHANGED = "tool_missing", "tool_changed"


@dataclass(frozen=True)
class ConnectorTool:
    name: str                        # the engine's record
    remote: str                      # what the server calls it
    digest: str                      # definition_digest() of the approved definition
    # The answer as (JSON text for a model, how many items); None: its fields are the record's result.
    shape: Callable[[Any, int], tuple[str, int]] | None = None
    reads_text: bool = True          # False: it still works when an allowance of text is used up
    timeout_ms: int | None = None    # None: the record's


@dataclass(frozen=True)
class Connector:
    name: str
    module: str = ""                 # run as `python -m <module>`
    tools: tuple[ConnectorTool, ...] = ()
    service: bool = False            # somebody else runs it on this machine (services.py)
    env: tuple[str, ...] = ()        # the only variables the process is given; all are needed
    needs_secret: bool = False       # it has a credential in the tenant's encrypted store, under its name
    exit_reasons: Mapping[int, str] = field(default_factory=dict)
    errors: Mapping[str, str] = field(default_factory=dict)      # words in a tool error -> code
    lines: Mapping[str, str] = field(default_factory=dict)       # code -> what the person hears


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
    # Bookhound's own connector: a service that Bookhound runs. The engine is only a client of it.
    Connector("books", service=True, tools=(
        ConnectorTool(builtin.BOOKS_FIND, "bookhound_find_documents",
                      "0fc973f41632ef55011d425859780315bebbca7a17c0209ab1481513462558e0",
                      shape=library.found_books, reads_text=False),
        ConnectorTool(builtin.BOOKS_DETAILS, "bookhound_get_document",
                      "47b13ffdb4ddb0aebbd511ebe567bb1948e0ebbb7e8b2c8189f685e5eff3f832",
                      shape=library.details),
        ConnectorTool(builtin.BOOKS_PASSAGES, "bookhound_search_passages",
                      "818144d363541a4832da926344d13700f06fa457d4c75a12eeedd0ed4c66acad",
                      shape=library.found_passages),
        ConnectorTool(builtin.BOOKS_PAGE, "bookhound_read_pages",
                      "2d8962c9f34a2a8bcce0f7052553530fe407087afb0a060dd4fd0cdace7be59f",
                      shape=library.pages)),
        needs_secret=True,
        errors={"too many calls": "too_many_calls", "daily allowance": "allowance_used",
                "no document with that number": "not_found", "at most 3 pages": "too_many_pages",
                "comes before": "bad_range", "this document has": "bad_range",
                "not in the library yet": "not_read_yet", "too long to answer": "too_slow"},
        lines={
            "no_secret": "Your library isn't connected yet. You can add its key under Tools.",
            "key_lost": "I can't open the key for your library. Please enter it again under Tools.",
            "credential_refused": "Your library didn't accept its key. Please check it under Tools.",
            "not_running": "Your library isn't running right now.",
            "wrong_address": "I can't find your library at its address.",
            "too_many_calls": "I've asked your library too often just now. Try again in a minute.",
            "allowance_used": "I've read as much from your library as it allows for one day.",
            "not_found": "I can't find that one in your library.",
            "not_read_yet": "That one hasn't been read in full yet, so I can't open its pages."}),
)

ENV_NAMES: tuple[str, ...] = tuple(name for c in CONNECTORS for name in c.env)


def definition_digest(tool: Mapping[str, Any]) -> str:
    """The digest of a tool as its server lists it: everything that says what it is."""
    known = {k: tool.get(k) for k in ("name", "description", "inputSchema", "outputSchema")}
    text = json.dumps(known, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def problem(tool: ConnectorTool, listed: Mapping[str, Mapping[str, Any]], approved: Mapping[str, frozenset[str]] | None = None) -> str | None:
    """Why `tool` may not be used with the server that listed `listed` (by name); None when it may.
    `approved`: the versions the person approved themselves, beside the one of this release (approval.py)."""
    found = listed.get(tool.remote)
    if found is None:
        return TOOL_MISSING
    digest = definition_digest(found)
    return None if digest == tool.digest or digest in (approved or {}).get(tool.remote, ()) else TOOL_CHANGED
