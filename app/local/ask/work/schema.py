"""The typed records and the state of long work (VOX-WRK-013). Adapted from the owner's specification "Foundry".

A record is checked when it is made, and goes into the state as plain data. A claim without a source, and an estimate without its sum, cannot be made.
Channels that parallel steps write together have a reducer, so that their results are joined and none is lost.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

ClaimType = Literal["problem_stat", "funded_firm", "investor_request", "market_size", "competitor", "risk_signal", "statement", "audience", "pricing", "shift"]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(_Record):
    """A page of the web that was read. `text` is what was taken from it, word for word."""

    n: int = 0                          # its number on the page; given when it is joined with the others
    title: str
    url: str
    site: str
    opened: bool                        # false: only its excerpt in the search was read
    text: str
    subjects: list[str] = []            # what it was looked up for
    need: str = ""                      # and to prove what, the first time
    date: str | None = None


class Claim(_Record):
    """One statement and the pages that say it."""

    id: str
    type: ClaimType
    subject: str
    text: str = Field(min_length=3)
    refs: list[int] = Field(min_length=1)
    kind: Literal["fact", "estimate", "assumption"] = "fact"
    name: str = ""                      # the firm, when it is about one
    amount: str = ""                    # as the source writes it, such as "$14 million"
    when: str = ""
    as_of: str                          # the day it speaks of at the latest, for its age
    dated: bool = True                  # false: neither it nor its page says when, and `as_of` is the day it was read
    formula: str | None = None
    remembered: bool = False            # found by earlier work, and still fresh

    @model_validator(mode="after")
    def _its_sum(self) -> Claim:
        if self.kind == "estimate" and not self.formula:
            raise ValueError("an estimate shows its sum")
        return self


class Market(_Record):
    """Numbers in dollars. Only `size` is of a source; all else is a sum of assumptions, made by code."""

    size: float
    reach: float
    ours: list[float] = Field(min_length=2, max_length=2)
    share: float
    customers: list[int] = Field(min_length=2, max_length=2)
    price: int
    sum: str = Field(min_length=10)
    year: str
    of: str
    ref: int


class Task(_Record):
    """One search, for something that is missing."""

    need: str
    subject: str
    words: str
    reason: str


class Critique(_Record):
    """What the second look says of one thing."""

    of: str
    scores: dict[str, int]
    mean: float
    bar: float
    passed: bool
    words: str


# ── reducers ─────────────────────────────────────────────────────────────────


def join_sources(left: list[dict], right: list[dict]) -> list[dict]:
    """The same page twice is one, and keeps its number. A new one gets the next."""
    out, at = [dict(s) for s in left or []], {s["url"]: i for i, s in enumerate(left or [])}
    for s in right or []:
        if s["url"] in at:
            known = out[at[s["url"]]]
            known["subjects"] = list(dict.fromkeys([*known["subjects"], *s["subjects"]]))
            if len(s["text"]) > len(known["text"]):
                known |= {"text": s["text"], "opened": s["opened"] or known["opened"]}
        else:
            at[s["url"]] = len(out)
            out.append(dict(s) | {"n": len(out) + 1})
    return out


def join(left: dict, right: dict) -> dict:
    """By key. A value of None takes the entry out."""
    return {k: v for k, v in {**(left or {}), **(right or {})}.items() if v is not None}


def add(left: list, right: list) -> list:
    return [*(left or []), *(x for x in right or [] if x not in (left or []))]


def count(left: dict, right: dict) -> dict:
    return {k: (left or {}).get(k, 0) + (right or {}).get(k, 0) for k in {**(left or {}), **(right or {})}}


REDUCED = {"sources": join_sources, "claims": join, "read": join, "assessed": join, "critiques": join, "drawn": join, "written": join, "log": add, "looked": add, "caveats": add, "searched": add, "counted": count}


class WorkState(TypedDict, total=False):
    # what it begins with
    request: str
    about: str                          # what the person said about themselves
    begin: str                          # where the graph is entered
    origin: str | None                  # the page it goes on from
    before: list[dict]                  # pages of the same conversation
    # evidence
    rigor: str
    checklist: str
    subjects: list[dict]                # what is looked into: ideas, sections, circles of people
    tasks: list[dict]
    rounds: int
    unresolved: list[str]
    sources: Annotated[list[dict], join_sources]
    claims: Annotated[dict[str, dict], join]
    read: Annotated[dict[str, list[int]], join]         # subject -> the sources that were gone through for it
    searched: Annotated[list[str], add]
    counted: Annotated[dict[str, int], count]
    log: Annotated[list[str], add]      # what was decided, and why
    # `counted["beside"]`: true statements that were about something else
    looked: Annotated[list[list[str]], add]     # each search: [subject, what was missing, how much of it was there, the words]
    caveats: Annotated[list[str], add]
    # the second look
    critiques: Annotated[dict[str, dict], join]
    loops: int
    advice: str                         # what the second look wants changed
    # ideas
    frame: dict
    wanted: int
    ideas: list[dict]
    reserve: list[dict]
    assessed: Annotated[dict[str, dict], join]
    words: dict
    idea: dict
    # requirements and prototype
    why: dict
    people: list[dict]
    goals: dict
    stories: list[dict]
    parts: list[dict]
    build: dict
    plan: list[dict]
    launch: dict
    risks: dict
    change: str                         # what the person wants changed
    prd_id: str
    prototype_id: str
    map: dict
    drawn: Annotated[dict[str, dict], join]
    # build plan
    needs: dict
    design: dict
    holds: dict
    tools: dict
    tests: dict
    running: dict
    days: list[dict]
    show: dict
    # report and launch kit
    outline: dict
    leads: dict                         # section -> its answer in a few sentences
    short: dict
    readme: dict
    posts: dict
    who: dict
    # work as a skill says
    written: Annotated[dict[str, dict], join]   # the number of a part -> its blocks, and the same in short for later parts
    decisions: list[dict]
    todo: list[dict]
    # what comes out
    pages: list[dict]
    ending: dict                        # {text, card}


def changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What a step gives back: the channels that it changed, and of a joined one only what is new in it."""
    out = {}
    for k, v in after.items():
        old = before.get(k)
        if v == old or k not in WorkState.__annotations__:
            continue
        if k == "sources":
            known = {s["url"]: s for s in old or []}
            v = [s for s in v if known.get(s["url"]) != s]
        elif REDUCED.get(k) is join:
            v = {i: x for i, x in v.items() if (old or {}).get(i) != x} | {i: None for i in old or {} if i not in v}
        elif REDUCED.get(k) is add:
            v = [x for x in v if x not in (old or [])]
        elif REDUCED.get(k) is count:
            v = {i: x - (old or {}).get(i, 0) for i, x in v.items()}
        out[k] = v
    return out
