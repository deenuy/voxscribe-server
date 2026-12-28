"""Whether the models of the roles are there (VOX-CTL-003): a missing one is a state with a name, not a
run that fails for no reason the owner can see.

    problem(app)    one plain sentence for the roster, or None. It names the model and the roles

Which models are missing is runtime_status.missing_models, the one list that health and the dashboard
use too. The model server is asked at most every few seconds.
"""
from __future__ import annotations

import time
from collections import defaultdict

from app.local import runtime_status as rt
from app.local.agents.roles import agent_roles

FRESH_S = 5.0
NO_ANSWER = "The program that runs the models on this engine does not answer, so the agents cannot work."


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


async def _probe(app) -> dict | None:
    """What the model server has, or None when it does not answer."""
    known = getattr(app.state, "run_models", None)
    if known is None or time.monotonic() - known[0] > FRESH_S:
        known = app.state.run_models = (time.monotonic(), await rt.probe_runtime(app.state.settings.ollama_host))
    return known[1]


async def problem(app) -> str | None:
    settings = app.state.settings
    missing = rt.missing_models(settings, None if settings.providers == "fake" else await _probe(app))
    if missing is None:
        return NO_ANSWER
    tags, needed = {tag for _, tag in missing}, defaultdict(list)
    for role in agent_roles(app).values():
        if (tag := str(getattr(settings, role.model))) in tags:
            needed[tag].append(role.name)
    return " ".join(f"The model {tag} is not installed on this engine. Needed by: {_names(roles)}."
                    for tag, roles in needed.items()) or None
