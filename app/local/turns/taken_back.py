"""The first half of a question is taken back, because the person went on before its answer had a sound (VOX-TRN-002, VOX-TLS-003).

    take_back(app, turn, tenant)    True: that turn did nothing and is gone, so its words may be asked again together with the rest.
                                    False: it stands. Its answer has to be said, and what came after it is a turn of its own

The client cannot know which it is: "set a timer for ten minutes" starts the timer before a word of the answer is sent, and asked a second
time with "and thirty seconds" behind it there would be two. So the engine decides, by who answers and not by the words. Only what the reply
model says, which has no tools, and what the clock, the calculator and the forecast say can be taken back (TurnRouter.only_talk). A turn that
answered a question of ours, started or cancelled something, handed work on, told what was waiting, or is not known stands. In doubt it stands.

Nothing can begin in between: the router says that a turn is no talk before it does anything, and a turn that is talk is stopped in the same
step in which that is read.
"""
from __future__ import annotations

import asyncio
import logging

from app.local.voice.adapters.scope import scoped_pool

log = logging.getLogger("app.local.turns.taken_back")

WAIT_S = 2.5                    # until the turn is here and it is known who answers. A tool that is at work for longer has done something
LOOK_S = 0.02


def _of(delegate, turn_id: str) -> bool | None:
    """Whether the turn is only talk. None: not known yet."""
    turn, only = getattr(delegate, "only_talk", (None, None))
    return only if turn == turn_id else None


def _session(app, turn_id: str, tenant: str | None):
    """The conversation whose last turn this is."""
    sessions = getattr(app.state, "client_sessions", None)
    return next((s for s in sessions._open.values() if s.turn is not None and s.turn.turn_id == turn_id and s.context.tenant == tenant), None) if sessions else None


async def take_back(app, turn_id: str, tenant: str | None) -> bool:
    loop = asyncio.get_running_loop()
    until = loop.time() + WAIT_S
    # The question can be here before the turn is: they come on two connections, and a first turn has its conversation opened before it.
    while (s := _session(app, turn_id, tenant)) is None:
        if loop.time() >= until:
            return False
        await asyncio.sleep(LOOK_S)
    sessions, turn = app.state.client_sessions, s.turn
    while _of(s.delegate, turn_id) is None and not turn.source and not turn.task.done() and loop.time() < until:
        await asyncio.sleep(LOOK_S)
    if _of(s.delegate, turn_id) is not True or s.turn is not turn or turn.end_session:
        return False
    turn.stop()                                 # no step of the turn lies between the question above and this
    await asyncio.wait({turn.task})
    if _of(s.delegate, turn_id) is not True or turn.owed or s.ended:        # it was over already, and a line that was owed went out with it
        return False
    history = s.context.history
    history[:] = [m for m in history if history.turn_of(m) != turn_id] if hasattr(history, "turn_of") else history
    s.context.barge_in, s.context.played_text = False, ""
    sessions._spoken.pop((tenant, turn_id), None)       # nothing of it was heard, and nothing was interrupted
    sessions._job(_left_out(app, sessions, s, turn_id), "client-turn-taken-back")
    log.info("turn: taken back session_id=%s", s.id)
    return True


async def _left_out(app, sessions, s, turn_id: str) -> None:
    """Its rows stay, and nothing reads them as something that was said: the whole question has rows of its own."""
    await asyncio.gather(*list(getattr(app.state, "one_vox_jobs", ())), return_exceptions=True)
    with sessions._scope.bound(s.context.binding):
        try:
            async with scoped_pool(app).connection() as conn:
                await conn.execute("UPDATE turns SET left_out = true WHERE id = %s", (turn_id,))
                await conn.execute("UPDATE ask_runs SET left_out = true WHERE turn_id = %s", (turn_id,))
                await conn.commit()
        except Exception as exc:  # noqa: BLE001 - the half sentence is then in the history, and no more
            log.warning("turn: a half that was taken back is still in the history error=%s", type(exc).__name__)


def work_begun(app, turn) -> str | None:
    """The background work that this turn has handed on, as soon as there is one. The end of the turn tells it too, and a client that is
    interrupted never gets there."""
    sessions = getattr(app.state, "client_sessions", None)
    s = sessions._open.get(turn.session_id) if sessions is not None else None
    handed = getattr(s.delegate, "handed", None) if s is not None and s.turn is turn else None
    return handed.run_id if handed is not None else None
