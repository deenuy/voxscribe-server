"""A specialist, as a file says it. The same steps with another file are another specialist, and a changed file has a new version."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Budget:
    """Of one piece of work. `minutes` counts only time that it may use: waiting for a person who is talking is not counted."""

    minutes: int
    fetches: int
    model_calls: int


@dataclass(frozen=True)
class AgentSpec:
    id: str
    name: str
    version: int
    mandate: str
    graph: str                          # which steps: a name that the worker knows (app/local/worker.py)
    tools: tuple[str, ...]
    model_policy: Mapping[str, object]  # {role, at_once}: the role of a model that is loaded anyway, never a model of its own
    budget: Budget
    memory_scope: tuple[str, ...]       # the tables that are its own
    output_schema: Mapping[str, str]
    rubric: tuple[str, ...]             # what is good, in words, for the model that judges
    schedules: tuple[str, ...]          # what it may own: kinds of routines


_LISTS = ("tools", "memory_scope", "rubric", "schedules")


def load(path: Path) -> AgentSpec:
    """A file that is wrong stops the start, and is not found out in the middle of a piece of work."""
    said = yaml.safe_load(path.read_text(encoding="utf-8"))
    spec = AgentSpec(**{k: tuple(v) if k in _LISTS else Budget(**v) if k == "budget" else v for k, v in said.items()})
    if spec.version < 1 or not spec.tools or min(spec.budget.minutes, spec.budget.fetches, spec.budget.model_calls) < 1:
        raise ValueError(f"the specialist {spec.id} needs a version, tools and a budget")
    if spec.model_policy.get("at_once") != 1:
        raise ValueError(f"the specialist {spec.id}: one call of a model at a time")
    return spec
