"""The one place a turn hands work to the background.

A turn never waits for a tool that leaves the device or for a run. The router (router.py) decides by
rule, or from the reply model's marker, that a request is background work, and calls hand_over().
In the personal product with runs turned on the work is a run (app/local/agents/turns.py), unless it is
one plain web search: that is the delegate lane's, which answers in seconds. Everywhere else all of it is.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.local.agents import turns as runs
from app.local.agents.rules import only_the_web
from app.local.tools import builtin
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext
from app.local.turns import goes_out, one
from app.local.voice.delegate_lane import DelegateLane, DelegateTask

_WEB = builtin.TOOLS["web"].id


@dataclass(frozen=True)
class Handover:
    """What became of a request.

    refusal  the scripted line that says why it may not run; nothing was started
    task     the delegate lane's task, when it took the request
    run_id   the run that was started, when a run took it; the route returns it to the client"""

    refusal: str | None = None
    task: DelegateTask | None = None
    run_id: str | None = None


def for_the_web(app, request: str, session_id: str | None) -> bool:
    """Whether a request leaves for the web, and is not work on what the person keeps."""
    return only_the_web(request) and not runs.asks_for_run(request) or one.starts(app, request, session_id)


async def hand_over(app, lane: DelegateLane, request: str, *, said: str, session_id: str | None,
                    turn_id: str | None, about: str | None = None) -> Handover:
    """`request` is what to do; `said`, the person's own words of this turn. `about`: the tool whose page they were typed on."""
    web = about == _WEB if about is not None else only_the_web(request) and not runs.asks_for_run(request)
    web = web or about is None and one.starts(app, request, session_id)         # a place near the person: the lane hands it to the answer graph
    taken = None if web else await runs.hand_over(app, request, said=said, session_id=session_id, turn_id=turn_id, about=about)
    if taken is not None:
        return Handover(refusal=taken.line, run_id=taken.run_id)
    # Only words that the rules let go leave (turns/goes_out.py), whoever hands them over.
    if about is None and not (request := goes_out.held(request)):
        return Handover(refusal=goes_out.UNCLEAR)
    # The lane's one tool is web search: it is refused here, before the lane, so the person hears
    # why at once and no task is started (PL41).
    refused = await tool_runtime.preflight(
        app, builtin.WEB_SEARCH, CallContext(session_id=session_id, turn_id=turn_id))
    if refused is not None:
        return Handover(refusal=refused.line)
    return Handover(task=lane.submit(request, session_id=session_id, turn_id=turn_id))
