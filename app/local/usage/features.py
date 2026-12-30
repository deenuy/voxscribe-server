"""What a model was asked for. The caller says it; the call finds it, whatever lies between the two.

    with doing("summary"):
        await asyncio.to_thread(summarize, ...)

It travels with the task and into a worker thread. Inside a generator that yields, use it only around what does
not yield, or it stays set for whoever reads the generator.
"""
from __future__ import annotations

import contextvars
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

OTHER = "other"

# Add a feature here before the code that asks a model for it. The second part is what a person reads.
FEATURES: Mapping[str, str] = {
    "reply": "Answering you",
    "warm_up": "Keeping the voice model ready",
    "speed_test": "Testing the speed",
    "web_search": "Answers from the web",
    "added_connector": "Answers from a connector you added",
    "background_run": "Work done by the agents",
    "ask": "Questions about your recordings and documents",
    "work": "Reports and other long work",
    "scout": "Finding roles for you",
    "watch": "Reading what a watch of the news found",
    "live_help": "Help during a recording",
    "notes": "Writing out your notes",
    "summary": "Summaries",
    "title": "Titles",
    "tasks": "Finding tasks",
    "memory": "Remembering and recalling",
    "memory_upkeep": "Keeping memory in order",
    "reading": "Reading your documents",
    OTHER: "Something else",
}

_doing: contextvars.ContextVar[str | None] = contextvars.ContextVar("voxscribe_ai_feature", default=None)


def current(default: str = OTHER) -> str:
    return _doing.get() or default


@contextmanager
def doing(feature: str) -> Iterator[None]:
    if feature not in FEATURES:
        raise ValueError(f"{feature!r} is not in the list of features (app/local/usage/features.py)")
    token = _doing.set(feature)
    try:
        yield
    finally:
        _doing.reset(token)
