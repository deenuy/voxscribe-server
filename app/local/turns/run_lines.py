"""What a voice client says about background work that its conversation began (VOX-AGT-010, VOX-RPL-013).

The voice runs on a client. The engine's own device is then silent, and for a while nobody said the answer of a run: it was ready, and stayed
in the app. The client is told by an event that the run ended, and asks for the line when it can be said.

    line(app, run, late=)   the sentences to say now, decided by the gate: the answer (given once), that it did not work, that a change waits
                            for a yes, or with `late` that it takes longer. Nothing when the conversation is over

The rules are those of agents/delivery.py. What was said is part of the conversation, so "who wrote that?" has something to mean, and the
conversation stays open for a question on it. Nothing here logs a sentence.
"""
from __future__ import annotations

from app.local import tenancy
from app.local.agents import delivery
from app.local.agents import records as r
from app.local.turns.client_sessions import speaking_s


def _conversation(app, run: r.Run):
    """(the client's conversations, the open one that began this run or None)"""
    sessions = getattr(app.state, "client_sessions", None)
    found = sessions._open.get(run.session_id or "") if sessions is not None else None
    return sessions, found if found is not None and found.context.tenant == tenancy.current_tenant() else None


def _told(sessions, s, sentences: list[str]) -> None:
    """It was said between two turns: it belongs to the conversation, and the wait for the next turn begins again after it."""
    s.context.history.append({"role": "assistant", "content": " ".join(sentences)})
    s.last_reply = list(sentences)
    if s.turn is not None and s.turn.done is None:
        return                                  # a turn is being answered, and its own end counts
    s.used_at = sessions._now()
    s.quiet_at = s.used_at + speaking_s(" ".join(sentences))
    if s.idle is not None:
        s.idle.cancel()
    sessions._wait_for_next(s)


async def line(app, run: r.Run, *, late: bool = False) -> list[delivery.Sentence]:
    sessions, conversation = _conversation(app, run)
    if conversation is None or not delivery.may_say(app, run):
        return []
    if run.state == r.WAITING_APPROVAL:
        said, _ = await delivery.gated(app, delivery.CHANGE_WAITS, (), key=f"run:{run.id}")
    elif run.state in r.OPEN_STATES:
        said = (await delivery.gated(app, delivery.LATE_LINE, (), key=f"run:{run.id}"))[0] if late else []
    elif run.state in (r.FINISHED, r.FAILED):
        said = await delivery.take(app, run)
    else:
        said = []
    if said:
        _told(sessions, conversation, [s.text for s in said])
    return said
