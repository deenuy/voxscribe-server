"""What this Mac can answer while the engine is away (VOX-RPL-013 item 8): the time and the date, and sums.

The same rules as on the engine and no model: the clock of this machine and the calculator, whose lines are fixed around a
value that was worked out. Each still passes the policy's gate, here. Nothing that is kept somewhere is read or written, so
a reminder is never said to be set: the person is told that it was not, or, when the connection broke after the words had
left, that this is not known. Nothing is done later in the engine's place. Each turn asks the engine first, so the
answers are the engine's again with the first one it takes.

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
from app.local.voice.controls import ControlIntent, detect_control
from app.local.voice.host import is_closing

AWAY = "I can't reach your engine right now"
SUM = "That's {answer}."                       # the calculator's own line (tools/builtin.py)
NOT_SET = f"{AWAY}, so nothing was set. Please ask me again in a moment."
NOT_KNOWN = "I lost your engine in the middle of that, so I don't know whether it was done. Please check when it is back."
NOT_ALL = f"{AWAY}, so I can only tell the time and do sums."
GOODBYE = "Goodbye."


class Alone:
    def __init__(self, settings, profile) -> None:
        self._settings = settings
        self._gate = CorePolicyGate(load_policy(profile, settings))
        self.able = resolve_mode(profile, settings) == "personal"

    def loudness(self, text: str) -> str | None:
        """"Louder" and "quieter" are the voice's own, and need no engine: what to do, or None."""
        control = detect_control(text)
        return control.value if self.able and control in (ControlIntent.VOLUME_UP, ControlIntent.VOLUME_DOWN) else None

    async def answer(self, text: str, *, nothing_sent: bool = True, answers: bool = False) -> str | None:
        """The one sentence for these words, or None when the gate has something against it. `nothing_sent` False: the
        connection broke after the words had left, so the engine may have done what they ask. `answers`: the engine had asked
        something, such as whether to set it."""
        said = await self._found(text, nothing_sent, answers)
        return said if self.able and self._gate.check(said, user_text=text).decision == GATE_PASS else None

    async def itself(self, text: str) -> str | None:
        """The time, the date or a sum, or None: then the engine is waited for."""
        said = await self._own(text)
        return said if said and self.able and self._gate.check(said, user_text=text).decision == GATE_PASS else None

    async def _own(self, text: str) -> str | None:
        route = reply_chain.route_turn(self._settings, text)
        if route is not None and route[0] == "clock":
            return route[1]
        if (expression := calc.match(text)) is not None:
            try:
                return SUM.format(**await calc.execute({"expression": expression}))
            except ToolFailed:
                return "That sum has no answer."
        return None

    async def _found(self, text: str, nothing_sent: bool, answers: bool) -> str:
        if (own := await self._own(text)) is not None:
            return own
        if answers or any(record(text) is not None for record in about.RECORDS.values()):
            return NOT_SET if nothing_sent else NOT_KNOWN
        if is_closing(text, ""):
            return GOODBYE
        return NOT_ALL
