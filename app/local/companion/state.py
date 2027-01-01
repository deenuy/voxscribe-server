"""The session of the person with Vox, the same whether they write or speak. In the engine's memory alone, for two hours: in no database, log
or event. It goes when they have something forgotten. A passing feeling is never kept as a fact about them."""
from __future__ import annotations

import contextlib
import copy
import re
import time
from collections import deque
from collections.abc import Iterator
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
    since_question: int = 9             # replies since one ended in a question
    since_name: int = NAME_EVERY
    since_tease: int = 2
    teasing: str = ""                   # their word for this session ("ease up"); empty: the setting holds
    here: bool = False                  # "I'm here for you" was said
    pending: dict | None = None         # what Vox offered and they have not answered: {"offer", "intent", "args", "key", "at"}
    tied: deque = field(default_factory=lambda: deque(maxlen=4))           # the projects that help was tied to lately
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


@contextlib.contextmanager
def trial(moment: str = "") -> Iterator[Trial]:
    """What happens to the state in here happens to a copy: for an answer that is begun before the person's turn is over, and may never be
    said. `Trial.settle()` lets it count. `moment`: what kind of moment the words were then."""
    who, held = tenancy.current_tenant(), state()
    tried = _STATES[who] = copy.deepcopy(held)
    try:
        yield Trial(held, tried, held.at, moment)
    finally:
        if _STATES.get(who) is tried:
            _STATES[who] = held


@dataclass(frozen=True)
class Trial:
    before: State
    after: State
    at: float
    moment: str = ""

    def fits(self, moment: str) -> bool:
        """Whether it still holds: nothing else was said or forgotten meanwhile, and the words are the same kind of moment as they were. An
        answer planned as banter is never given to somebody who turned out to be in trouble."""
        return moment == self.moment and _STATES.get(tenancy.current_tenant()) is self.before and self.before.at == self.at

    def settle(self) -> None:
        """It counts from now on."""
        _STATES[tenancy.current_tenant()] = self.after


def clear() -> None:
    _STATES.pop(tenancy.current_tenant(), None)


OFFER_S = 5 * 60.0                # an offer waits this long for its yes
FALLBACKS: dict[str, int] = {}  # how often code wrote what a model usually writes, by what it was. Counts alone, for the log
REPLIES: dict[str, int] = {}    # ... and how often a model's own words stood


def offer(what: str, intent: str, args: dict | None = None, *, key: str | None = None) -> None:
    """Vox offered something. A yes to it within five minutes, in the same conversation, is taken for that and for nothing else."""
    state().pending = {"offer": what, "intent": intent, "args": args or {}, "key": key, "at": time.monotonic()}


def offered(intent: str, *, key: str | None = None) -> dict | None:
    """The open offer of this kind in this conversation, or None."""
    held = state().pending
    if held is None or held["intent"] != intent or held["key"] != key or time.monotonic() - held["at"] > OFFER_S:
        return None
    return held


def withdrawn(intent: str | None = None, *, key: str | None = None) -> None:
    """Something else was said: the offer is no longer open. With `intent`, only one of that kind in that conversation."""
    held = _STATES.get(tenancy.current_tenant())
    if held is not None and held.pending is not None and (intent is None or (held.pending["intent"], held.pending["key"]) == (intent, key)):
        held.pending = None


def counted(what: str, *, by_code: bool) -> tuple[int, int]:
    """One more reply of this kind, and whether code had to write it. (how often code wrote it, how often it was asked for)"""
    REPLIES[what] = REPLIES.get(what, 0) + 1
    if by_code:
        FALLBACKS[what] = FALLBACKS.get(what, 0) + 1
    return FALLBACKS.get(what, 0), REPLIES[what]


def grams(text: str) -> set[tuple[str, ...]]:
    w = re.findall(r"[\w']+", text.replace("’", "'").casefold())
    return {tuple(w[i:i + GRAM]) for i in range(len(w) - GRAM + 1)}


def sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if x]
