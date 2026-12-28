"""The working state of one run, and its only encoding: plain JSON (VOX-AGT-009). Pure.

decode() accepts exactly the fields below with exactly their types and nothing else. No value in it
names a class, a module or a function, so reading it back can only ever make this record.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from typing import Any

VERSION = 1
MAX_CHARS = 1_000_000

# The steps of the graph beside the roles' own (app/local/agents/graph.py).
TOOL, APPROVAL, END = "tool", "approval", "end"


class StateUnreadable(ValueError):
    """Saved state that is not this engine's own."""


@dataclass
class RunState:
    next: str                                   # the step to take: a role, TOOL, APPROVAL or END
    agent: str                                  # the role that holds the work
    task: str
    path: list[str] = field(default_factory=list)       # the roles that hold the task, sender first
    plan: str | None = None                             # the rule that chose the tools, if one did
    calls: list[dict] = field(default_factory=list)     # its calls still to make: tool, args, say
    pending: dict | None = None     # the call being made: id, tool, args, say, retried
    proposal: str | None = None                         # the proposal the run waits for
    notes: list[dict] = field(default_factory=list)     # what the working role read: source, text, outside
    results: list[dict] = field(default_factory=list)   # the answers of roles: agent, text, outside
    lines: list[str] = field(default_factory=list)      # scripted lines of the answer, in order
    library: dict | None = None     # a question about books: what is asked and what came back (library/desk.py)
    about: str | None = None        # the tool whose page the request was typed on: nothing else may answer it
    cards: list[dict] = field(default_factory=list)     # the answer for a screen (app/local/cards.py)
    answer: str | None = None
    limit: str | None = None
    error: str | None = None
    used_s: float = 0.0             # working time before the present stretch
    since: str | None = None        # when the present stretch began; None while it waits
    version: int = VERSION


_TYPES: dict[str, tuple[type, ...]] = {
    "next": (str,), "agent": (str,), "task": (str,), "path": (list,), "plan": (str, type(None)),
    "calls": (list,), "pending": (dict, type(None)), "proposal": (str, type(None)), "notes": (list,),
    "results": (list,), "lines": (list,), "answer": (str, type(None)), "limit": (str, type(None)),
    "library": (dict, type(None)), "about": (str, type(None)), "cards": (list,),
    "error": (str, type(None)), "used_s": (float, int), "since": (str, type(None)), "version": (int,),
}
_ITEMS: dict[str, type] = {"path": str, "calls": dict, "notes": dict, "results": dict, "lines": str, "cards": dict}
_KEYS = {
    "calls": {"tool": str, "args": dict, "say": str},
    "pending": {"id": str, "tool": str, "args": object, "say": str, "retried": bool},
    "notes": {"source": str, "text": str, "outside": bool},
    "results": {"agent": str, "text": str, "outside": bool},
    "library": {"ask": dict, "seen": list},
}


def encode(state: RunState) -> str:
    return json.dumps(asdict(state), ensure_ascii=False)


def decode(raw: Any) -> RunState:
    """Raises StateUnreadable. `raw` is JSON text or what the database made of it."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        raise StateUnreadable("not JSON") from None
    if isinstance(data, dict):
        data = {"library": None, "about": None, "cards": [], **data}        # a run that waited when this engine was brought up to date
    if not isinstance(data, dict) or set(data) != {f.name for f in fields(RunState)}:
        raise StateUnreadable("not the engine's fields")
    if data["version"] != VERSION:
        raise StateUnreadable("another version")
    for name, kinds in _TYPES.items():
        value = data[name]
        if not isinstance(value, kinds) or (isinstance(value, bool) and bool not in kinds):
            raise StateUnreadable(f"{name}: wrong type")
    for name, kind in _ITEMS.items():
        if not all(isinstance(v, kind) for v in data[name]):
            raise StateUnreadable(f"{name}: wrong item")
    for name, keys in _KEYS.items():
        for item in ([data[name]] if name in ("pending", "library") and data[name] else data[name] or []):
            if set(item) != set(keys) or not all(isinstance(item[k], t) for k, t in keys.items()):
                raise StateUnreadable(f"{name}: wrong item")
    return RunState(**data)
