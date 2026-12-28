"""What moves between the steps of the graph, and the shapes the model must answer in.

Copied from Bookhound's agent/state.py (Apache License 2.0, see app/local/ask/__init__.py). Added here: what the
question names that VoxScribe has no connector for and whether it asks for a change. The reflection is one closed
question for each part and no open one: asked openly, a model finds something missing nearly every time.
"""
from __future__ import annotations

from typing import TypedDict

from pydantic import BaseModel, Field

from app.local.ask.tools.base import Call


class Plan(BaseModel):
    question: str = Field(description="The question rewritten to stand alone, using the conversation if needed")
    simple: bool = Field(description="True when one search is clearly enough")
    parts: list[str] = Field(description="What a complete answer must cover, one short phrase each", max_length=5)
    calls: list[Call] = Field(min_length=1, max_length=4)
    elsewhere: list[str] = Field(default=[], max_length=3, description="Services the question names that are in neither list. Usually empty")
    changes: bool = Field(default=False, description="True only when the person asks to add, change, delete or send something")


class PartSeen(BaseModel):
    part: int = Field(description="The number of the part")
    covered: bool = Field(description="True when the passages answer this part, also in other words")
    passages: list[int] = Field(default=[], max_length=14, description="The numbers of the passages that cover it. Empty when it is not covered")
    search: str = Field("", max_length=300, description="Only when it is not covered: words to look for, for this part alone")
    tool: str = Field("", description="Only when it is not covered: where to look for it")


class Coverage(BaseModel):
    parts: list[PartSeen] = Field(description="One entry for each part, in their order", max_length=5)


class Verdict(BaseModel):
    claim: int
    supported: bool
    reason: str = Field(description="Under fifteen words")


class Verdicts(BaseModel):
    verdicts: list[Verdict]


class FollowUps(BaseModel):
    questions: list[str] = Field(description="Questions to ask next, at most three. Empty when nothing is left to ask")


class State(TypedDict, total=False):
    at: str             # the step that was taken last: what follows depends on it
    question: str
    history: list[dict]
    started: float
    checked: float      # when the last check of the answer ended
    simple: bool
    parts: list[str]
    calls: list[Call]
    notes: list[str]
    tried: list[tuple[str, str]]    # (tool, words) of every look so far
    evidence: list[dict]
    rounds: int
    revisions: int
    fixed: str | None   # the answer is this sentence of ours, and no model writes one
    answer: str
    cut: bool           # the time ran out while it was written
    kept: bool          # a second draft was not finished, so the first one stands with its checks
    aims: list[int | None]          # for each call, the part it was made for
    dry: list[int]                  # the parts a search of their own found nothing new for. They are not searched again
    unfinished: bool                # the check for gaps did not finish
    gaps: list[str]                 # what was not found, for the writer and for the reader
    checks: dict
