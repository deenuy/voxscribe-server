"""How the newest answer was written: how long the first word took, how fast the rest came, and when each part arrived.

The meter fills an `Answer` while it measures the call (app/local/usage/meter.py), so nothing is timed twice. It is kept
in memory only, one for each person, and is gone with the engine. It holds times, counts, codes and the name of a model:
the text itself never gets here, only the fact that a piece of it came.
"""
from __future__ import annotations

import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

State = Literal["waiting", "writing", "done", "stopped", "failed"]
WAITING, WRITING, DONE, STOPPED, FAILED = "waiting", "writing", "done", "stopped", "failed"

# What a person is given to hear or read. Keeping the model warm is no answer, and neither is a test of its speed.
FEATURES = frozenset({"reply", "web_search", "added_connector"})

MOST_SAMPLES = 128
CLOSEST_MS = 10             # pieces that come closer together than this are one sample
COLD_LOAD_MS = 1000         # a model that is in memory is ready in a fraction of this


class Pace:
    """When the pieces of one answer arrived, as (milliseconds since the request, pieces so far).

    The number of samples is bounded whatever the length: when it is reached every second one goes and new ones come half
    as often. The counts are totals, so the speed between any two samples stays right. A reader that is held up for a
    moment finds several pieces at once. They are one sample, and its speed is the average over the wait, not a jump."""

    def __init__(self) -> None:
        self.samples: list[tuple[int, int]] = []
        self.pieces = 0
        self._closest, self._opened = CLOSEST_MS, 0

    def piece(self, ms: int) -> None:
        self.pieces += 1
        if self.samples and ms - self._opened < self._closest:
            self.samples[-1] = (ms, self.pieces)
            return
        if len(self.samples) >= MOST_SAMPLES:
            self.samples = self.samples[::2]
            self._closest *= 2
        self.samples.append((ms, self.pieces))
        self._opened = ms


@dataclass
class Answer:
    """One answer, from the request to its last word. What was not measured is None, never 0."""

    model: str
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    state: State = WAITING
    error_code: str | None = None
    first_token_ms: int | None = None
    tokens: int | None = None               # counted by the model server, never estimated
    tokens_per_second: float | None = None  # from its own clock: the time it wrote, without the wait before
    load_ms: int | None = None              # reading the model into memory, as the model server measured it
    pace: Pace = field(default_factory=Pace)
    changed: Callable[[Answer], Any] = field(default=lambda _answer: None, repr=False)

    @property
    def cold_start(self) -> bool | None:
        return None if self.load_ms is None else self.load_ms >= COLD_LOAD_MS

    # ── called by the meter ──────────────────────────────────────────────────

    def piece(self, ms: int) -> None:
        self.pace.piece(ms)
        if self.first_token_ms is None:
            self.first_token_ms, self.state = ms, WRITING
            self.changed(self)

    def over(self, state: State, *, error_code: str | None = None, tokens: int | None = None,
             writing_s: float | None = None, loading_s: float | None = None) -> None:
        self.state, self.error_code, self.tokens = state, error_code, tokens
        if tokens and writing_s:
            self.tokens_per_second = round(tokens / writing_s, 1)
        self.load_ms = None if loading_s is None else round(loading_s * 1000)
        self.changed(self)


class Answers:
    """The newest answer of each person."""

    MOST = 64                               # people, the one who was away longest goes first

    def __init__(self) -> None:
        self._now: dict[str | None, Answer] = {}
        self._last: OrderedDict[str | None, Answer] = OrderedDict()

    def begin(self, person: str | None, answer: Answer) -> None:
        self._now[person] = answer

    def end(self, person: str | None, answer: Answer) -> None:
        """An answer that was given up before its first word is forgotten: the engine begins some on a guess, while the
        person is still talking. One that failed stays, because the person got nothing."""
        if self._now.get(person) is not answer:
            return
        del self._now[person]
        if answer.first_token_ms is None and answer.state != FAILED:
            return
        self._last[person] = answer
        self._last.move_to_end(person)
        while len(self._last) > self.MOST:
            self._last.popitem(last=False)

    def newest(self, person: str | None) -> Answer | None:
        return self._now.get(person) or self._last.get(person)

    def forget(self, person: str | None) -> None:
        self._now.pop(person, None)
        self._last.pop(person, None)


def view(answer: Answer) -> Mapping[str, Any]:
    """An answer as the API gives it (app/local/routers/runtime.py)."""
    return {"id": answer.id, "model": answer.model, "state": answer.state, "errorCode": answer.error_code, "at": answer.at,
            "firstTokenMs": answer.first_token_ms, "tokens": answer.tokens, "tokensPerSecond": answer.tokens_per_second,
            "loadMs": answer.load_ms, "coldStart": answer.cold_start,
            "samples": [{"ms": ms, "pieces": pieces} for ms, pieces in answer.pace.samples]}
