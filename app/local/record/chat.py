"""A typed question, for the record: read from the events that its page gets, so that every way of answering it is seen alike."""
from __future__ import annotations

import time
from collections.abc import Callable

from app.local.record.keeper import CHAT, COMPLETE, FAILED, STOPPED, recorder


class Watch:
    """`emit` in the place of the page's. `over` when the work has ended by itself, failed or was stopped."""

    def __init__(self, app, emit: Callable[[dict], None], *, client: dict | None = None, pressed: bool = False, persona: str | None = None, prompts: str | None = None) -> None:
        self._who = {"persona": persona, "prompts": prompts}
        self._record, self._emit, self._client, self._pressed = recorder(app), emit, client, pressed
        self._began, self._turn, self._shown, self._done = time.monotonic(), "", False, False

    def emit(self, event: dict) -> None:
        self._emit(event)
        kind = event.get("type")
        if kind == "started":
            self._turn, thread = event["id"], event["threadId"]
            self._record.began(CHAT, thread, **self._who)
            self._record.turn(CHAT, thread, self._turn)
            if self._client:
                self._record.says(CHAT, thread, None, self._client)
        elif not self._turn:
            return
        elif kind in ("token", "done", "blocks") and not self._shown:
            self._shown = True
            self._record.first(self._turn, int((time.monotonic() - self._began) * 1000))
        if kind == "done":
            self._record.routed(self._turn, event.get("intent"), "pressed" if self._pressed else "rule")
            self._over(COMPLETE)

    def _over(self, state: str, error: str | None = None) -> None:
        if self._turn and not self._done:
            self._done = True
            self._record.over(self._turn, state, error=error)

    def failed(self, code: str) -> None:
        self._over(FAILED, code)

    def stopped(self) -> None:
        self._over(STOPPED)
