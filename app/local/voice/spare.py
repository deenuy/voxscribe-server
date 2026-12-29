"""When the reply model does not answer (VOX-RPL-008): a second model when one is set, and an honest line when none is.

    words(ask, model, spare)    the model's words. `ask(name)` starts a model
    may_ask(model)              whether it is worth asking now

A model that failed twice in a row is left alone for a while, so that the person does not wait for the same fault with
every question. After that one question tries it again, and an answer puts it back.

    working ──two failures──> resting ──COOL_S──> one try ──an answer──> working
                                  ^                  └──a failure──┐
                                  └────────────────────────────────┘

Only the time to the first word counts: a model that has begun is not replaced in the middle of a sentence.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

log = logging.getLogger("app.local.voice.spare")

FIRST_WORD_S = 12.0             # longer than loading the model takes (about 8 s)
FAILURES = 2
COOL_S = 30.0

# Rules need no model, so this is true whenever it is said. A scripted line for a reply that holds nothing.
DOWN_LINE = "I can't think that one through right now. Reminders, timers, your calendar and sums still work."


class ModelDown(RuntimeError):
    """No model answers."""


@dataclass
class _State:
    failures: int = 0
    again_at: float = 0.0       # resting until then


_states: dict[str, _State] = {}


def may_ask(model: str, *, now: Callable[[], float] = time.monotonic) -> bool:
    state = _states.get(model)
    return state is None or state.failures < FAILURES or now() >= state.again_at


def _failed(model: str, why: str) -> None:
    state = _states.setdefault(model, _State())
    state.failures += 1
    if state.failures >= FAILURES:
        state.again_at = time.monotonic() + COOL_S
    log.warning("reply model: no answer model=%s why=%s failures=%d", model, why, state.failures)


def _answered(model: str) -> None:
    if (state := _states.pop(model, None)) is not None and state.failures >= FAILURES:
        log.info("reply model: answers again model=%s", model)


def _hold(model: str) -> None:
    """One question tries a resting model; the others go on without it meanwhile."""
    state = _states.get(model)
    if state is not None and state.failures >= FAILURES:
        state.again_at = time.monotonic() + FIRST_WORD_S


async def words(ask: Callable[[str], AsyncIterator[str]], model: str, spare: str | None = None,
                *, first_word_s: float | None = None) -> AsyncIterator[str]:
    """Raises ModelDown when no model gave a first word. What fails later is the caller's to handle."""
    for name in dict.fromkeys(m for m in (model, spare) if m):
        if not may_ask(name):
            continue
        _hold(name)
        source = ask(name)
        try:
            try:
                async with asyncio.timeout(first_word_s or FIRST_WORD_S):
                    first = await anext(source, None)
            except (TimeoutError, RuntimeError) as exc:
                _failed(name, type(exc).__name__)
                continue
            _answered(name)                     # it also answers when it has nothing to say
            if first is None:
                return
            yield first
            async for word in source:
                yield word
            return
        finally:
            aclose = getattr(source, "aclose", None)
            if aclose is not None:
                await aclose()
    raise ModelDown("no reply model answers")
