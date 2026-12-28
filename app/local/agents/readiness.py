"""Whether the models of the roles are there (VOX-CTL-003): a missing one is a state with a name, not a
run that fails for no reason the owner can see.

    problem(app)    one plain sentence for the roster, or None. It names the model and the roles

The local model server is asked at most every few seconds. An engine with pretend models has no problem.
"""
from __future__ import annotations

import time
from collections import defaultdict

from app.local.agents.roles import agent_roles
from app.local.model_service import tag_installed
from app.local.runtime_status import probe_runtime

FRESH_S = 5.0
NO_ANSWER = "The program that runs the models on this engine does not answer, so the agents cannot work."


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


async def _installed(app) -> list[str] | None:
    """What the model server has, or None when it does not answer."""
    known = getattr(app.state, "run_models", None)
    if known is None or time.monotonic() - known[0] > FRESH_S:
        host = app.state.settings.ollama_host.strip().rstrip("/")
        found = await probe_runtime(host if "://" in host else f"http://{host}")
        known = app.state.run_models = (time.monotonic(), None if found is None else [
            m.get("name") or m.get("model") for m in found["installed"]])
    return known[1]


async def problem(app) -> str | None:
    settings = app.state.settings
    if settings.providers == "fake":
        return None
    installed = await _installed(app)
    if installed is None:
        return NO_ANSWER
    needed = defaultdict(list)
    for role in agent_roles(app).values():
        needed[str(getattr(settings, role.model))].append(role.name)
    missing = [f"The model {model} is not installed on this engine. Needed by: {_names(roles)}."
               for model, roles in needed.items() if not tag_installed(model, installed)]
    return " ".join(missing) or None
