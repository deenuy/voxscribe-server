"""What this Mac can answer while the engine is away (VOX-RPL-013 item 8): the time and the date, and sums.

The same rules as on the engine and no model: the clock of this machine and the calculator, whose lines are fixed around a
value that was worked out. Each still passes the policy's gate, here. Nothing that is kept somewhere is read or written, so
a reminder is never said to be set: the person is told that it was not.

Off unless VOXSCRIBE_ANSWER_ALONE=on, and only in the personal product. Otherwise a client speaks nothing but the
engine's sentences.
"""
from __future__ import annotations

from voxscribe.session.ports import GATE_PASS

from app.local import reply_chain
from app.local.tools import calc
from app.local.tools.runtime import ToolFailed
from app.local.turns import about
from app.local.voice.adapters.gate_policy import CorePolicyGate, load_policy, resolve_mode

AWAY = "I can't reach your engine right now"
SUM = "That's {answer}."                       # the calculator's own line (tools/builtin.py)
NOT_SET = f"{AWAY}, so nothing was set. Please ask me again in a moment."
NOT_ALL = f"{AWAY}, so I can only tell the time and do sums."


class Alone:
    def __init__(self, settings, profile) -> None:
        self._settings = settings
        self._gate = CorePolicyGate(load_policy(profile, settings))
        self.able = resolve_mode(profile, settings) == "personal"

    async def answer(self, text: str) -> str | None:
        """The one sentence for these words, or None when the gate has something against it."""
        said = await self._found(text)
        return said if self.able and self._gate.check(said, user_text=text).decision == GATE_PASS else None

    async def _found(self, text: str) -> str:
        route = reply_chain.route_turn(self._settings, text)
        if route is not None and route[0] == "clock":
            return route[1]
        if (expression := calc.match(text)) is not None:
            try:
                return SUM.format(**await calc.execute({"expression": expression}))
            except ToolFailed:
                return "That sum has no answer."
        if any(record(text) is not None for record in about.RECORDS.values()):
            return NOT_SET
        return NOT_ALL
