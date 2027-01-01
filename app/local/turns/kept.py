"""A turn whose client lost its connection is run once and told once (VOX-RPL-013).

    start(sessions, text, turn_id=...)    the turn with this id: the one that runs, the one that is over, or a new one
    stop(sessions, turn_id)               the person spoke over its reply, or ended the conversation

A client that leaves stops its reply: that is how the engine learns of an interruption. A client whose network went is not
there either, and its question would end in the middle and be asked again: a second search, a second timer. So a client can
ask with `keep`. Then nobody reading is a lost connection and the turn goes on; the client says it when the reply is to stop.
Sent again with the same id it is never run a second time, whatever became of it.
"""
from __future__ import annotations

import asyncio
import logging
from weakref import WeakKeyDictionary

from app.local.gate_records import ENDED_CATEGORY
from app.local.turns.client_sessions import ClientSessions, Done, RunningTurn
from app.local.turns.text_reply import Sentence

log = logging.getLogger("app.local.turns.kept")

ROUTE = "kept"                  # told again from its rows
# A reply that is told from its row is one sentence. Its number is past any that was sent before, so a client that has a part
# of it says it all, and not nothing.
FIRST_INDEX = 1000
_TAKING: WeakKeyDictionary[ClientSessions, asyncio.Lock] = WeakKeyDictionary()     # one turn is looked up and begun at a time
CUT_OFF_LINE = "I was cut off in the middle of that, and I don't know whether it was done. Please ask me again."


async def start(sessions: ClientSessions, text: str, *, turn_id: str, session_id: str | None, tenant: str | None, identity, heard=None, drafted=None, **how) -> RunningTurn:
    if drafted is not None:
        sessions._drafts.close(tenant, drafted[0])
    if heard is not None:
        await sessions.heard(*heard, tenant=tenant)
    async with _TAKING.setdefault(sessions, asyncio.Lock()):        # the same turn twice at once is one
        found = sessions.sent_before(tenant, turn_id) or await _from_rows(sessions, turn_id, tenant, identity)
        if found is not None:
            log.info("turn: sent again after a lost connection session_id=%s over=%s", found.session_id, found.done is not None)
            return found
        return await sessions.begin(text, session_id, turn_id, tenant, identity, keep=True, drafted=drafted, **how)


async def _from_rows(sessions: ClientSessions, turn_id: str, tenant: str | None, identity) -> RunningTurn | None:
    """A turn that is in no open conversation any more: the conversation ended with it, or the engine was started again. Without
    a reply it was cut off. It is not run again then: what it was doing may have been done."""
    with sessions._scope.bound(sessions._binding(tenant, identity)):
        row = await sessions._store.kept_turn(turn_id)
    if row is None:
        return None
    meeting, reply = row
    turn = RunningTurn(meeting, turn_id, keep=True)
    turn.first_index = FIRST_INDEX
    turn.emit(Sentence(reply, "pass", "ok") if reply else Sentence(CUT_OFF_LINE, "replace", ENDED_CATEGORY["failed"]))
    turn.complete = turn.settling = True
    turn.finish(Done(turn_id, meeting, ROUTE, sessions._gate.policy_version, False))
    return turn


def stop(sessions: ClientSessions, turn_id: str, tenant: str | None) -> bool:
    turn = sessions.sent_before(tenant, turn_id)
    if turn is None or turn.task is None or turn.task.done():
        return False
    turn.stop()
    return True
