"""The session of the person with Vox, the same whether they write or speak. In the engine's memory alone, for two hours: in no database, log
or event. It goes when they have something forgotten. A passing feeling is never kept as a fact about them."""
from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field

from app.local import assembled, epoch, tenancy

HOLDS_S = 2 * 60 * 60.0
NAME_EVERY = 3
GRAM = 4                        # so many words in a row, said before, are a phrase that is not said again
CHEEKY, LIGHT, OFF = "cheeky", "light", "off"
TEASE_EVERY = {CHEEKY: 3, LIGHT: 6}     # of the casual replies, one in so many


@dataclass
class State:
    feeling: str = ""
    intensity: int = 0
    support: str = "none"               # listen, help or none
    moves: deque = field(default_factory=lambda: deque(maxlen=8))
    phrases: deque = field(default_factory=lambda: deque(maxlen=500))
    openers: deque = field(default_factory=lambda: deque(maxlen=10))
    shown: deque = field(default_factory=lambda: deque(maxlen=12))         # examples that were shown lately
    lines: deque = field(default_factory=lambda: deque(maxlen=16))         # which lines about who they are were said
    used: set = field(default_factory=set)                                  # names that were said already: a project, a place
    asked_again: dict = field(default_factory=dict)                         # a question of theirs -> how often it came
    questions: int = 0                  # replies in a row that ended in one
    since_name: int = NAME_EVERY
    since_tease: int = 2
    teasing: str = ""                   # their word for this session ("ease up"); empty: the setting holds
    here: bool = False                  # "I'm here for you" was said
    at: float = field(default_factory=time.monotonic)
    epoch: int = field(default_factory=epoch.now)


_STATES: dict[str | None, State] = {}


def on(app) -> bool:
    return assembled.on(app)


def state() -> State:
    """The person's, whichever way they talk. A new one after two hours, and after something was forgotten."""
    who = tenancy.current_tenant()
    held = _STATES.get(who)
    if held is None or time.monotonic() - held.at > HOLDS_S or held.epoch != epoch.now():
        held = _STATES[who] = State()
    return held


def clear() -> None:
    _STATES.pop(tenancy.current_tenant(), None)


def grams(text: str) -> set[tuple[str, ...]]:
    w = re.findall(r"[\w']+", text.replace("’", "'").casefold())
    return {tuple(w[i:i + GRAM]) for i in range(len(w) - GRAM + 1)}


def sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if x]
