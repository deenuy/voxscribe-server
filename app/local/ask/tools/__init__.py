"""Where Ask may look. All of these read, none of them writes, and every one runs in the tenant's scope.

That is the main defence against instructions hidden in a document: the worst a hijacked plan can do is another search.

To add one, write its file and list it in TOOLS. The planner's prompt, the names it may use and what the page shows
follow from that list and from what is connected (app/local/ask/survey.py).

Copied from Bookhound's tools/__init__.py (Apache License 2.0, see app/local/ask/__init__.py). Changed here: a source
that cannot be used is told to the person by its code, and never as an exception's text.
"""
from __future__ import annotations

import logging
from dataclasses import replace

from app.local import tenancy
from app.local.ask.tools import (
    ask_library,
    get_outline,
    read_apple_reminders,
    read_calendar,
    read_pages,
    read_promises,
    read_reminders,
    read_things,
    recall_answers,
    recall_memory,
    recall_project_memory,
    search_conversations,
    search_documents,
    search_files,
    search_ideas,
    search_library,
    search_own,
    search_passages,
    search_project,
    search_recordings,
    search_web,
)
from app.local.ask.tools.base import Call, Found, Look, Tool, Unavailable, failed_as

log = logging.getLogger("app.local.ask.tools")

# In the order the planner reads them.
TOOLS: dict[str, Tool] = {m.TOOL.name: m.TOOL for m in (
    search_files, search_project, recall_project_memory, search_own, search_recordings, search_documents, search_ideas, search_conversations,
    search_passages, ask_library, search_library, read_pages, get_outline,
    read_calendar, read_apple_reminders, read_things, read_reminders, read_promises, recall_memory, recall_answers, search_web)}


async def run(call: Call, look: Look, limit: int) -> Found:
    """(evidence, note for the planner). A tool that fails gives a note and says why in `look.failed`, not an exception."""
    tool = TOOLS[call.tool]
    if (why := look.why_not(tool)) is not None:
        return [], f"cannot be used now: {why}"
    try:
        found, note = await tool.run(call, replace(look, limit=limit))
        return found[:limit], note
    except Unavailable as exc:
        if exc.code not in _ABOUT_THE_CALL:
            look.failed[failed_as(tool, exc.code)] = exc.code
        return [], f"failed: {exc.code}"
    except tenancy.TenantRequiredError:
        raise
    except Exception as exc:  # noqa: BLE001 - the planner is told, and the answer goes on with what the others found
        log.warning("ask: a tool failed tool=%s error=%s", tool.name, type(exc).__name__)
        look.failed[tool.source] = "failed"
        return [], "failed"


# What was asked for was wrong, not the source.
_ABOUT_THE_CALL = frozenset({"not_found", "too_many_pages", "bad_range", "not_read_yet", "invalid_args"})
