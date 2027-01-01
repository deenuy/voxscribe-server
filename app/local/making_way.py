"""The large model makes way for a person, in the middle of an answer (VOX-AGT-004 item 5).

A summary and the tasks after it ask the large model for half a minute. Both models share one graphics processor and one memory, so the
voice's model is thrown out while the large one works. MakesWay begins no call while a conversation is open. When one begins while an
answer is being made, the answer is thrown away, and made again when the conversation is over. The model server stops at once when nobody
reads its answer any more. It is what harness/gate.py does for the worker, which is another process and asks the database.

What it cannot do: while the model is being loaded or reads the request, no word comes, so it notices only with the first one.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator

from voxscribe.knowledge.llm_stream import ProviderUnavailable

from app.local.voice import replying

log = logging.getLogger("app.local.making_way")

LOOK_S = 0.5


class MakesWay:
    """A streaming model around another one. It is called in a thread, as core's functions do.

    conversing   whether a conversation is open now
    stop()       nothing is waited for and nothing is asked any more: whoever wanted the answer is gone, or their data is being erased
    """

    patience_s = replying.AT_MOST_S     # a caller that puts a limit on an answer adds this: waiting for people is not the model's fault

    def __init__(self, inner, conversing: Callable[[], bool] = lambda: False) -> None:
        self._inner, self._conversing, self._stopped = inner, conversing, threading.Event()

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def stop(self) -> None:
        self._stopped.set()

    def stream(self, system: str, prompt: str, max_tokens: int = 2048) -> Iterator[str]:
        yield from self._whole(lambda: self._inner.stream(system, prompt, max_tokens))

    def complete(self, system: str, prompt: str, max_tokens: int = 2048) -> str:
        return "".join(self._whole(lambda: self._inner.stream(system, prompt, max_tokens)))

    def _wait(self, until: float) -> None:
        while time.monotonic() < until and (self._conversing() or replying.lately(replying.QUIET_S)):
            if self._stopped.wait(LOOK_S):
                break
        if self._stopped.is_set():
            raise ProviderUnavailable("nobody waits for this answer any more")

    def _whole(self, begin: Callable[[], Iterator[str]]) -> list[str]:
        until = time.monotonic() + self.patience_s
        while True:
            self._wait(until)
            before, words, source = replying.last(), [], begin()
            try:
                for word in source:
                    if self._stopped.is_set() or (replying.last() != before or self._conversing()) and time.monotonic() < until:
                        break
                    words.append(word)
                else:
                    return words
            finally:
                getattr(source, "close", lambda: None)()
            log.info("making way: the answer is given up, and made again when the conversation is over")
