"""Career Scout (docs/career-scout.md): the agent that finds and assesses founding and engineering leadership roles, and learns what suits
the person. Personal product only, behind a switch (VOXSCRIBE_SCOUT_AGENT_ENABLED). With the switch off nothing here runs, and its routine is
looked after by Vox as before.

    in the worker (app/local/worker.py)
      spec.yaml      what it is: mandate, tools, budget, rubric. A change of it is a new version
      graph.py       the steps of one time: load_profile .. publish. The job logic itself is ask/routines/ (research, boards, facts)
      judge.py       what the local model says of a page, and the points for the order
      evidence.py    the words of the page behind each fact. A fact without them is taken back
    in the engine
      handover.py    a time of its routine is handed to the worker, and waited for beside the scheduler. No worker: it is done as before
      desk.py        the one place where Vox passes a question on, and where a chat with the agent begins
      chat.py        the small graph of that chat
      profile.py     what it looks for, in versions
      learning.py    what the person saves and skips changes the weights, a little at a time
      service.py     start and stop, who looks after a routine, a time in the shadow

It writes to nothing of Vox: not to what Vox remembers, not to its manner. It sends nothing, applies nowhere and has no calendar.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger("app.local.ask.scout")

ID = "career-scout"             # its key in personal/presets.yaml, in spec.yaml and in the rows


def on(app) -> bool:
    settings = getattr(getattr(app, "state", None), "settings", None)
    if not (getattr(settings, "scout_agent_enabled", False) and getattr(settings, "research_routines", False)):
        return False
    # lazy: everything about routines reads this module
    from app.local.tools.network import product_mode

    return product_mode(app) == "personal"


async def asked(app, question, emit: Callable[[dict], None]) -> dict | None:
    """Of a typed question: the answer, when it is the agent's to give. None: it is not, or something went wrong before anything was said,
    and Vox goes on as if there were no agent. The one place where Vox passes something on (with `asked_aloud`)."""
    if not on(app) or question.routine is not None:
        return None
    from app.local.ask.scout import desk  # lazy: only with the switch on

    try:
        return await desk.typed(app, question, emit)
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("scout: a question was not taken error=%s", type(exc).__name__)
        return None


async def asked_aloud(app, text: str, read: Callable[[str, int | None], Awaitable[list[str]]]) -> list[str] | None:
    """The same for what is said to Vox. `read`: says the finds of a time of a routine, so that "the second one" means one of them then."""
    if not on(app):
        return None
    from app.local.ask.scout import desk  # lazy: only with the switch on

    try:
        return await desk.aloud(app, text, read)
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("scout: a spoken question was not taken error=%s", type(exc).__name__)
        return None


async def told_aloud(app, r, run: dict, found: list[dict]) -> tuple[str, list[dict]]:
    """Of a time of the routine that the agent looks after: (the sentence that says who found it and when, the finds as they are known now)."""
    from app.local.ask.scout import desk  # lazy: only with the switch on

    _, found = await desk.as_known(app, run, found)
    return await desk.opening(app, r, run, len(found)), found


async def start(app) -> None:
    """With the engine. A fault here costs the agent and nothing else."""
    if on(app):
        from app.local.ask.scout import service  # lazy: only with the switch on

        try:
            await service.start(app)
        except Exception as exc:  # noqa: BLE001 - see above
            log.error("scout: not started error=%s", type(exc).__name__)


async def stop(app) -> None:
    if on(app):
        from app.local.ask.scout import service  # lazy: only with the switch on

        await service.stop(app)
