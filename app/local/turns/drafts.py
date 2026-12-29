"""An answer begun before the person's turn is over (VOX-RPL-001).

While a pause is judged and the last words are still being written down, a client may send what it has. The reply model
starts on it, and the turn that follows takes what is ready when it holds the same words. The model is all that starts:
no rule is asked, no tool is called and nothing is recorded, so a draft that is thrown away leaves nothing behind.

One draft for each person at a time: the voice's model answers one request after another, and an old draft would stand
in the way of the new one.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from app.local.voice.partials import spec_text_changed

log = logging.getLogger("app.local.turns.drafts")

KEEP_S = 10.0                   # nobody came back for it


@dataclass
class _Draft:
    session_id: str | None      # None: for the first turn of a conversation that is not open yet
    text: str
    started: Any                # an iterator over the model's words, with cancel()
    timer: asyncio.TimerHandle


class Drafts:
    def __init__(self) -> None:
        self._of: dict[str | None, _Draft] = {}

    def keep(self, tenant: str | None, session_id: str | None, text: str, started: Any) -> None:
        self.drop(tenant)
        timer = asyncio.get_running_loop().call_later(KEEP_S, self.drop, tenant)
        self._of[tenant] = _Draft(session_id, text, started, timer)

    def take(self, tenant: str | None, session_id: str | None, text: str, *, usable: bool = True) -> Any | None:
        """The draft of these words, or None. Either way it is not kept any longer. `usable` False: the turn needs
        instructions that the draft was asked without."""
        draft = self._of.pop(tenant, None)
        if draft is None:
            return None
        draft.timer.cancel()
        fits = usable and draft.session_id == session_id and not spec_text_changed(draft.text, text)
        log.info("draft: %s", "taken" if fits else "thrown away")
        if fits:
            return draft.started
        draft.started.cancel()
        return None

    def drop(self, tenant: str | None) -> None:
        if (draft := self._of.pop(tenant, None)) is not None:
            draft.timer.cancel()
            draft.started.cancel()

    def drop_all(self) -> None:
        for tenant in list(self._of):
            self.drop(tenant)
