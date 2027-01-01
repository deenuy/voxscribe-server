"""The large model makes way for a person, in the middle of an answer (VOX-AGT-004 item 5).

A summary and the tasks after it ask the large model for half a minute. Both models share one graphics processor and one memory, so the
voice's model is thrown out while the large one works. `replying.quiet()` keeps such a call from beginning while somebody talks. MakesWay
does the rest: when a person begins to talk or to write while the answer is being made, the answer is thrown away, and made again when
they have been quiet for a while. The model server stops at once when nobody reads its answer any more.

What it cannot do: while the model is being loaded or reads the request, no word comes, so it notices only with the first one.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator

from app.local.voice import replying

log = logging.getLogger("app.local.making_way")

LOOK_S = 0.5


class MakesWay:
    """A streaming model around another one. It is called in a thread, as core's functions do."""

    patience_s = replying.AT_MOST_S     # a caller that puts a limit on an answer adds this: waiting for people is not the model's fault

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def stream(self, system: str, prompt: str, max_tokens: int = 2048) -> Iterator[str]:
        yield from self._whole(lambda: self._inner.stream(system, prompt, max_tokens))

    def complete(self, system: str, prompt: str, max_tokens: int = 2048) -> str:
        return "".join(self._whole(lambda: self._inner.stream(system, prompt, max_tokens)))

    def _whole(self, begin: Callable[[], Iterator[str]]) -> list[str]:
        until = time.monotonic() + self.patience_s
        while True:
            before, words, source = replying.last(), [], begin()
            try:
                for word in source:
                    if replying.last() != before and time.monotonic() < until:
                        break
                    words.append(word)
                else:
                    return words
            finally:
                getattr(source, "close", lambda: None)()
            log.info("making way: a person began, the answer is made again later")
            while time.monotonic() < until and replying.lately(replying.QUIET_S):
                time.sleep(LOOK_S)
