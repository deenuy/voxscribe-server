"""What a tool of Ask is. Each one is a file in this folder that ends in `TOOL = Tool(...)`.

Copied from Bookhound's tools/base.py (Apache License 2.0, see app/local/ask/__init__.py). Added here: which source a
tool belongs to, and what a tool is given to read with.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.local.ask import reasons
from app.local.ask.project import Project
from app.local.tools import audit
from app.local.tools.registry import tool_registry
from app.local.tools.runtime import CallContext, ToolOutcome, ToolResult

PASSAGE_CHARS = 1200            # of one place, as much as the library's connector gives
MOST_PASSAGES = 6               # of one call


# The planner fills this in. The model reads this schema, so a docstring here would change the prompt.
class Call(BaseModel):
    tool: str
    why: str = Field(description="What this step should find, in under twelve words", max_length=300)
    query: str = Field("", max_length=300, description="The words to look for, or the time in the person's own words such as 'next week'. A self-contained phrase, not a question fragment")
    document_id: int | None = Field(None, description="Only for read_pages and get_outline: the book's number")
    start_page: int | None = None
    end_page: int | None = None


@dataclass
class Look:
    """What a tool may use while one question is answered. `limit` is how many places this call may fill."""

    app: Any
    question: str
    thread: str
    now: datetime
    user: str | None = None
    limit: int = MOST_PASSAGES
    # tool id -> reason: what turned out not to work while it was used. It is not asked again for this question.
    failed: dict[str, str] = field(default_factory=dict)
    told: list[tuple[str, str]] = field(default_factory=list)       # (code, sentence): said beside the answer
    asks: list[str] = field(default_factory=list)      # what the writer is asked instead, when the passages are of another thing than was asked about
    spent: Counter = field(default_factory=Counter)     # characters of book text, for this question
    only: frozenset[str] = frozenset()      # the sources the person narrowed to; empty: everything
    project: Project | None = None          # the project of this session
    files: tuple[str, ...] = ()             # the files that were added to this question
    said: str = ""                          # what they told about themselves and their goal in this conversation: for the writer, never for a search
    before: list[str] = field(default_factory=list)     # their earlier requests to the web in this conversation
    names: tuple[str, ...] = ()             # of the person: never part of a search
    web: bool = False                       # this question is for the web and for nothing they keep
    soon: bool = False                      # a fact that came up in a conversation: one search with their own words, and a sentence or two
    routine: Any = None                     # the routine it is for (app/local/ask/routines/store.py)
    seen: frozenset[str] = frozenset()      # pages that were shown before (web.key_of)
    within: bool = False                    # look at what belongs to the project, and at nothing else

    def why_not(self, tool: Tool) -> str | None:
        """Why this tool is not asked again for this question."""
        return self.failed.get(tool.source) or self.failed.get(f"{tool.source}/{tool.part}")

    @property
    def inside(self) -> str | None:
        """The project whose things alone are looked at; None: everything the person keeps."""
        return self.project.id if self.within and self.project else None

    @property
    def pool(self):
        return self.app.state.store.pool


def failed_as(tool: Tool, code: str) -> str:
    """Under which name a failure is kept. A permission is given for one half of a tool, the rest is of the whole."""
    return f"{tool.source}/{tool.part}" if tool.part and code == "not_permitted" else tool.source


Found = tuple[list[dict], str]


@dataclass(frozen=True)
class Tool:
    """`run` returns passages that can be cited, and a note for the planner."""

    name: str
    about: str                                      # what the planner is told
    run: Callable[[Call, Look], Awaitable[Found]]
    source: str                                     # one of VoxScribe's own (survey.OWN), or the id of GET /v1/tools
    doing: str                                      # what the page says while it looks
    records: tuple[str, ...] = ()                   # the records of the tool runtime it calls. All of them only read
    part: str = ""                                  # what this half of a source is called, when each half can fail by itself
    beside: int = 0                                 # so many places of its own, beside those of the other tools; its note is the step's text
    alone: bool = False                             # a hint for the planner: nothing it finds can be cited


class Unavailable(Exception):
    """This source cannot be used, for a reason with a sentence of its own (reasons.py)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def passage(kind: str, source: str, key: str, title: str, text: str, *, page: int | None = None, section: str = "",
            locator: str = "", doc_type: str = "", **ref: Any) -> dict:
    """One place in the evidence. `key` says what it is a part of; `ref` is what opens it."""
    return {"kind": kind, "source": source, "key": key, "title": " ".join(title.split())[:200] or "Untitled", "page": page,
            "section": " ".join((section or "").split())[:200], "locator": (locator or "")[:80], "doc_type": doc_type, "text": text, "ref": ref}


async def through_the_runtime(look: Look, name: str, args: dict, execute: Callable[[dict], Awaitable[ToolResult]] | None = None) -> ToolOutcome:
    """One call of a reading record: permission, network decision, time limit and audit row are the runtime's."""
    from app.local.connectors import executor
    from app.local.tools import runtime

    spec = tool_registry(look.app).get(name)
    if spec is None or spec.side_effect != "read":
        raise ValueError(f"{name} does not only read")          # a fault of ours, never of a plan
    ctx = CallContext(session_id=None, turn_id=None)
    outcome = await (executor.run(look.app, name, args, ctx) if execute is None else runtime.call(look.app, name, args, ctx, execute))
    if not outcome.executed:
        raise Unavailable(outcome.status if outcome.status == audit.INVALID_ARGS else reasons.plain(outcome.error_code) or "failed")
    return outcome
