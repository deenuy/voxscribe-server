"""An answer begun before the person's turn is over (VOX-RPL-001, VOX-WAK-013 item 9).

While a pause is judged and the last words are still being written down, a client may send what it has. The reply model
starts on it, and the turn that follows takes what is ready when it holds the same words. The model is all that starts:
no rule acts, no tool is called, nothing leaves the machine, and no word of it is stored or logged. A draft that is
thrown away leaves a count of the model's tokens behind and nothing else.

The words of one turn are an `utterance`, with a `revision` for each time they were sent. That is what keeps an old
draft from being taken for a new one, however late it arrives:

    begin(u, 1)     started
    withdraw(u, 1)  the person went on speaking: stopped now, not when the next one comes
    begin(u, 2)     started; a late begin(u, 1) is refused from here on
    close(u)        the turn is here: nothing of this utterance starts any more
    take(u, 2)      the draft, when it is this revision and holds the same words

One draft for each person at a time: the voice's model answers one request after another, and an old draft would stand
in the way of the new one. MOST of them for one utterance, and KEEP_S for each.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

from app.local.voice.partials import spec_text_changed

log = logging.getLogger("app.local.turns.drafts")

KEEP_S = 10.0                   # nobody came back for it
MOST = 4                        # for one utterance: somebody who thinks aloud does not keep the model busy
CLOSED = 1 << 31

# What became of the drafts of one turn, for its trace.
TAKEN = "taken"
CHANGED = "words_changed"       # the turn holds other words, or a later revision than the one that was started
NOT_FITTING = "needs_more"      # the turn needs instructions that the draft was asked without
BY_RULE = "by_rule"             # a rule answered
WITHDRAWN = "withdrawn"         # the person went on, and nothing was started after it


@dataclass
class _Draft:
    session_id: str | None      # None: for the first turn of a conversation that is not open yet
    text: str
    started: Any                # an iterator over the model's words, with cancel()
    timer: asyncio.TimerHandle
    began: float
    utterance: str | None
    revision: int


@dataclass
class _Utterance:
    """The one that a person speaks now, or spoke last."""

    id: str | None = None
    refused: int = 0            # this revision and those before it do not start (any more)
    started: int = 0


@dataclass(frozen=True)
class Outcome:
    """`lead_ms`: how long before the turn asked for it the draft had begun. 0 when it was not used."""

    what: str
    started: int
    lead_ms: int = 0


class Drafts:
    def __init__(self) -> None:
        self._of: dict[str | None, _Draft] = {}
        self._now: dict[str | None, _Utterance] = {}
        self._outcome: dict[str | None, Outcome] = {}

    def may_begin(self, tenant: str | None, utterance: str | None, revision: int) -> bool:
        if utterance is None:               # a client of before the revisions
            return True
        now = self._now.get(tenant)
        return now is None or now.id != utterance or revision > now.refused and now.started < MOST

    def keep(self, tenant: str | None, session_id: str | None, text: str, started: Any,
             utterance: str | None = None, revision: int = 0) -> None:
        self._stop(tenant)
        now = self._now.get(tenant)
        if now is None or now.id != utterance or utterance is None:
            now = self._now[tenant] = _Utterance(utterance)
        now.refused, now.started = max(now.refused, revision), now.started + 1
        timer = asyncio.get_running_loop().call_later(KEEP_S, self._stop, tenant)
        self._of[tenant] = _Draft(session_id, text, started, timer, time.monotonic(), utterance, revision)

    def withdraw(self, tenant: str | None, utterance: str, revision: int) -> bool:
        """The person went on speaking, or there is no turn after all. This revision and those before it are stopped,
        and do not start when they arrive only now."""
        now = self._now.get(tenant)
        if now is None or now.id != utterance:
            now = self._now[tenant] = _Utterance(utterance)
        now.refused = max(now.refused, revision)
        draft = self._of.get(tenant)
        if draft is None or draft.utterance != utterance or draft.revision > revision:
            return False
        self._stop(tenant)
        log.info("draft: withdrawn")
        return True

    def close(self, tenant: str | None, utterance: str | None) -> None:
        """The turn itself is here."""
        if utterance is None:
            return
        now = self._now.get(tenant)
        if now is None or now.id != utterance:
            now = self._now[tenant] = _Utterance(utterance)
        now.refused = CLOSED

    def take(self, tenant: str | None, session_id: str | None, text: str, *, usable: bool = True,
             revision: tuple[str, int] | None = None) -> Any | None:
        """The draft of these words, or None. Either way it is not kept any longer. `usable` False: the turn needs
        instructions that the draft was asked without. `revision` is what the client sent last."""
        draft = self._of.pop(tenant, None)
        if draft is None:
            return None
        draft.timer.cancel()
        same = (draft.session_id == session_id and not spec_text_changed(draft.text, text)
                and (revision is None or revision == (draft.utterance, draft.revision)))
        what = TAKEN if same and usable else NOT_FITTING if same else CHANGED
        self._note(tenant, what, int((time.monotonic() - draft.began) * 1000) if what == TAKEN else 0)
        if what == TAKEN:
            return draft.started
        draft.started.cancel()
        return None

    def outcome(self, tenant: str | None) -> Outcome | None:
        """What became of the drafts of the turn that is over, once; None when it had none. What is left is stopped."""
        if self._of.get(tenant) is not None:
            self._stop(tenant)
            self._note(tenant, BY_RULE)
        now = self._now.get(tenant)
        found = self._outcome.pop(tenant, None)
        if found is None and now is not None and now.started:
            found = Outcome(WITHDRAWN, now.started)
        if now is not None:
            now.started = 0
        return found

    def drop(self, tenant: str | None) -> None:
        """Everything of this person's."""
        self._stop(tenant)
        self._now.pop(tenant, None)
        self._outcome.pop(tenant, None)

    def drop_all(self) -> None:
        for tenant in [*self._of]:
            self.drop(tenant)

    def _note(self, tenant: str | None, what: str, lead_ms: int = 0) -> None:
        now = self._now.get(tenant)
        self._outcome[tenant] = Outcome(what, now.started if now is not None else 1, lead_ms)
        log.info("draft: %s started=%d lead_ms=%d", what, self._outcome[tenant].started, lead_ms)

    def _stop(self, tenant: str | None) -> None:
        if (draft := self._of.pop(tenant, None)) is not None:
            draft.timer.cancel()
            draft.started.cancel()
