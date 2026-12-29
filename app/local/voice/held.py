"""The wake phrase set aside for a moment: the person dictates into a field, and what they say there is not for Vox.

The microphone stays as it is and its sound is let go unheard. It ends by itself after the time that was asked for, in the
process that listens: an app or a page that crashes in the middle cannot leave Vox deaf.
"""
from __future__ import annotations

import time
from collections.abc import Callable

LONGEST_S = 70.0                # one dictation and a little more
AFTER_S = 0.6                   # sound that is still on its way when the dictation ends


class Held:
    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now, self._until, self._quiet = now, 0.0, False

    @property
    def active(self) -> bool:
        return self._now() < self._until

    def hold(self, seconds: float) -> None:
        """Set aside for so long; 0 ends it."""
        if seconds > 0 or self.active:
            self._until = self._now() + (min(seconds, LONGEST_S) if seconds > 0 else AFTER_S)

    def over(self, gate) -> bool:
        """Whether this piece of sound is let go. What the gate had heard before is forgotten, so half a phrase from before
        and half of one from after never make a whole."""
        if not self.active:
            self._quiet = False
        elif not self._quiet:
            self._quiet = True
            gate.reset()
        return self._quiet
