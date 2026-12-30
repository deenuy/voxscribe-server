"""The tools of one specialist: those that its file names, and no other. A page that it reads can ask for nothing, for what stands in a page
is text for a model that has no tools at all. None of the tools that there are changes anything outside."""
from __future__ import annotations

from collections.abc import Callable, Mapping

from app.local.harness.spec import AgentSpec


class NotAllowed(Exception):
    def __init__(self, tool: str) -> None:
        super().__init__(f"this specialist has no tool {tool}")


class Toolbox:
    def __init__(self, spec: AgentSpec, there: Mapping[str, Callable]) -> None:
        if missing := [t for t in spec.tools if t not in there]:
            raise ValueError(f"the specialist {spec.id} names a tool that there is not: {missing[0]}")
        self._own = {name: there[name] for name in spec.tools}

    def __getitem__(self, name: str) -> Callable:
        if name not in self._own:
            raise NotAllowed(name)
        return self._own[name]
