"""The one place that measures a call of a model.

A call is wrapped in `Call`. When it is over, however it ended, one object writes both records of it: the row of the
ledger and the `model_call` step of the trace, so the two cannot disagree. A reply also leaves how it was written
(answers.py), from the same clock. What goes through here:

    llm_adapter.stream_reply        the reply model
    agents/models.py LocalModel     the models of a run (whose trace step is the run's own, from the same counts)
    metered(providers)              every other model and the embeddings, by wrapping what select_providers() made

A new provider is therefore metered by being one of the engine's providers. No record here holds a word of anybody: the
texts are counted, and go along with the trace's step only to a viewer on this machine (observability/langfuse.py). Nothing here raises into the call, but for one thing that is meant: a limit that the person set
to "stop" refuses a model outside their own machine (LimitReached).
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import threading
import time
import urllib.error
import uuid
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from voxscribe.knowledge.llm_stream import ProviderUnavailable

from app.local import tenancy
from app.local.observability import spans
from app.local.observability import trace as traces
from app.local.usage import answers, features
from app.local.usage.rates import Price

log = logging.getLogger("app.local.usage")

CHAT, EMBEDDING = "chat", "embedding"
OK, FAILED, STOPPED, REFUSED = "ok", "failed", "stopped", "refused"
UNREACHABLE, TIMED_OUT, LIMIT = "unreachable", "timed_out", "limit"
CHARS_PER_TOKEN = 4             # a rough rule for English, used only when the model server gives no count
_MOST = 2**31 - 1

# Said to the person, through the gate like every other sentence.
LIMIT_LINE = "That would go over the limit you set for AI outside your own machine, so I did not ask it. You can change the limit under AI usage."


class LimitReached(ProviderUnavailable):
    """The person's own limit stops this call. The text is for them to read."""

    code = LIMIT
    code_seen = "limit_reached"         # what a client is told

    def __init__(self) -> None:
        super().__init__(LIMIT_LINE)


@dataclass(frozen=True)
class Row:
    """One call, as it is kept."""

    id: str
    at: datetime
    tenant: str | None
    provider: str
    model: str
    feature: str
    kind: str
    own_machine: bool
    tokens_in: int
    tokens_out: int
    tokens_cached: int | None
    estimated: bool
    duration_ms: int
    status: str
    error_code: str | None
    rate_version: str | None
    cost_micros: int | None
    currency: str | None
    trace_id: str | None
    turn_id: str | None
    run_id: str | None


class Keeper(Protocol):
    """What the meter needs of the ledger (app/local/usage/ledger.py)."""

    def price(self, **call: Any) -> Price: ...
    def add(self, row: Row) -> None: ...
    def erased_since(self, tenant: str | None, began: float) -> bool: ...
    def follow(self, tenant: str | None, answer: answers.Answer) -> None: ...
    async def allows(self, tenant: str | None, feature: str) -> bool: ...
    def allows_from_a_thread(self, tenant: str | None, feature: str) -> bool: ...


_keeper: Keeper | None = None


def use(keeper: Keeper | None) -> None:
    """Where the rows go, set when the engine is made. None keeps none (senior care, classroom)."""
    global _keeper
    _keeper = keeper


_silent: Counter[str] = Counter()      # calls that wait for their first word, by model
_counting = threading.Lock()


def waited_for() -> set[str]:
    """The models that somebody waits for at this moment. One of them that is not in memory is being loaded."""
    with _counting:
        return set(_silent)


def on_own_machine(address: str, model: str) -> bool:
    """Whether a model server is the owner's own: this machine, or one in their own network. A model that the local
    server passes on to a hosted one is not, whatever the address."""
    tag = model.rpartition(":")[2]
    if tag == "cloud" or tag.endswith("-cloud"):
        return False
    name = urlsplit(address if "://" in address else f"http://{address}").hostname or ""
    try:
        there = ipaddress.ip_address(name)
        return there.is_loopback or there.is_private
    except ValueError:
        return name in ("localhost", "host.docker.internal") or name.endswith((".local", ".localhost"))


def estimate(chars: int) -> int:
    return -(-max(0, chars) // CHARS_PER_TOKEN)


def _code_of(exc: BaseException) -> str:
    """A failure as one word. The exception's text is not looked at: it can hold a prompt."""
    seen: BaseException | None = exc
    for _ in range(4):
        if seen is None:
            break
        if isinstance(code := getattr(seen, "code", None), str):
            return code
        if isinstance(seen, urllib.error.HTTPError):
            return f"status_{seen.code}"
        if isinstance(seen, (TimeoutError, httpx.TimeoutException)) or isinstance(getattr(seen, "reason", None), TimeoutError):
            return TIMED_OUT
        if isinstance(seen, (httpx.TransportError, urllib.error.URLError, ConnectionError)):
            return UNREACHABLE
        seen = seen.__cause__
    return "error"


class Call:
    """One call of a model, as a block: `with Call(...) as call:`. Leaving it, by any way, is the end of the call.

    timeout_s   how long the caller waits: a call cancelled after that has timed out, one cancelled before was stopped
    step        False when the caller writes the trace's step itself, from the same counts
    answer      filled with how the answer was written; a reply is then the person's newest one
    """

    def __init__(self, *, provider: str, model: str, own_machine: bool, chars_in: int, kind: str = CHAT,
                 feature: str | None = None, timeout_s: float | None = None, step: bool = True,
                 answer: answers.Answer | None = None) -> None:
        self.provider, self.model, self.own_machine, self.kind = provider, model, own_machine, kind
        self.feature = features.current(feature or features.OTHER)
        self.code: str | None = None            # a caller that knows better why it failed says so
        self._chars_in, self._chars_out, self._counts = chars_in, 0, (None, None, None)
        self._cut_off, self._waits, self._answer, self._server_s = False, False, answer, (None, None)
        self._timeout_s, self._step, self._first_ms = timeout_s, step, None
        self._keeper, self._trace, self._tenant = _keeper, traces.current(), tenancy.current_tenant()
        self._at, self._began = datetime.now(UTC), time.monotonic()
        self._asked: Any = None                 # what the model was given, and the pieces of its answer: for the trace's viewer on this machine
        self._wrote: list[str] = []

    # ── what the caller says while it runs ───────────────────────────────────

    async def permit(self) -> None:
        """Raises LimitReached when the person's limit stops this call. The owner's own models are never asked about."""
        if not self.own_machine and self._keeper is not None and not await self._keeper.allows(self._tenant, self.feature):
            raise LimitReached

    def permit_from_a_thread(self) -> None:
        if not self.own_machine and self._keeper is not None and not self._keeper.allows_from_a_thread(self._tenant, self.feature):
            raise LimitReached

    def asked(self, messages: Any) -> None:
        """What the model is given. It goes with the trace's step to a viewer on this machine (observability/langfuse.py), and into no record here."""
        self._asked = messages

    def wrote(self, text: str) -> None:
        """A piece of the answer came. Its length is taken, not the piece."""
        if self._first_ms is None or self._answer is not None:
            ms = self._ms()
            if self._first_ms is None:
                self._first_ms = ms
                self._waiting(False)
            if self._answer is not None:
                self._answer.piece(ms)
        self._chars_out += len(text)
        if self._asked is not None:
            self._wrote.append(text)

    def counted(self, tokens_in: Any, tokens_out: Any, cached: Any = None, *, writing_s: float | None = None,
                loading_s: float | None = None) -> None:
        """What the model server says it read and wrote, and how long it wrote and loaded the model, where it says so."""
        self._server_s = (writing_s, loading_s)
        self._counts = tuple(n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None
                             for n in (tokens_in, tokens_out, cached))

    def cut_off(self) -> None:
        """The answer ended without its last line, which has the counts. The call itself did not fail."""
        self._cut_off = True

    # ── the end ──────────────────────────────────────────────────────────────

    def __enter__(self) -> Call:
        self._waiting(True)
        if self._answer is not None and self._keeper is not None and self.feature in answers.FEATURES:
            self._keeper.follow(self._tenant, self._answer)
        return self

    def __exit__(self, kind, exc, _tb) -> None:
        self._waiting(False)
        try:
            self._answered(exc)
            self._over(exc)
        except Exception as wrong:  # noqa: BLE001 - measuring never changes what it measures
            log.warning("usage: a call was not recorded error=%s", type(wrong).__name__)

    def _waiting(self, waits: bool) -> None:
        if waits == self._waits:
            return
        self._waits = waits
        with _counting:
            _silent[self.model] += 1 if waits else -1
            if _silent[self.model] <= 0:
                del _silent[self.model]

    def _answered(self, exc: BaseException | None) -> None:
        if self._answer is None:
            return
        status, code = self._ending(exc)
        state = {OK: answers.DONE, STOPPED: answers.STOPPED}.get(status, answers.FAILED)
        writing_s, loading_s = self._server_s
        self._answer.over(state, error_code=code, tokens=self._counts[1], writing_s=writing_s, loading_s=loading_s)

    def _ms(self) -> int:
        return min(int((time.monotonic() - self._began) * 1000), _MOST)

    def _ending(self, exc: BaseException | None) -> tuple[str, str | None]:
        if exc is None:
            return (STOPPED if self._cut_off else OK), None
        if isinstance(exc, LimitReached):
            return REFUSED, LIMIT
        if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
            late = self._timeout_s is not None and time.monotonic() - self._began >= self._timeout_s * 0.99
            return (FAILED, TIMED_OUT) if late else (STOPPED, None)
        return FAILED, spans.code(self.code or _code_of(exc)) or "error"

    def _tokens(self, status: str, code: str | None) -> tuple[int, int, int | None, bool]:
        """(in, out, cached, estimated). What the server did not count is estimated from the characters."""
        read, wrote, cached = self._counts
        # A call that ended before a word of the answer used nothing that is known of, unless the model was
        # reading when the caller gave up.
        used = status in (OK, STOPPED) or code == TIMED_OUT or self._first_ms is not None
        if self.kind == EMBEDDING and read is not None:
            wrote = 0
        estimated = read is None or wrote is None
        read = read if read is not None else estimate(self._chars_in) if used else 0
        wrote = wrote if wrote is not None else estimate(self._chars_out)
        return min(read, _MOST), min(wrote, _MOST), None if cached is None else min(cached, read), estimated

    def _over(self, exc: BaseException | None) -> None:
        if self._keeper is not None and self._keeper.erased_since(self._tenant, self._began):
            return                              # what was theirs is gone, and so is this
        ms, (status, code) = self._ms(), self._ending(exc)
        read, wrote, cached, estimated = (0, 0, None, False) if status == REFUSED else self._tokens(status, code)
        model = spans.kept({"model": self.model}).get("model", "unknown")
        if self._step and self._trace is not None and self.kind == CHAT:
            self._trace.model_call(model, duration_ms=ms, status=code if code == UNREACHABLE else status, error_code=code,
                                   first_token_ms=self._first_ms, tokens_in=read, tokens_out=wrote, estimated=estimated,
                                   load_ms=None if self._server_s[1] is None else round(self._server_s[1] * 1000),
                                   words=None if self._asked is None else (self._asked, "".join(self._wrote)))
        if self._keeper is None:
            return
        provider = spans.code(self.provider) or "unknown"
        price = Price(0, None, None) if status == REFUSED else self._keeper.price(
            provider=provider, model=model, own_machine=self.own_machine, at=self._at, tokens_in=read, tokens_out=wrote,
            cached=cached)
        joins = self._trace.joins if self._trace is not None else {}
        self._keeper.add(Row(
            id=str(uuid.uuid4()), at=self._at, tenant=self._tenant, provider=provider, model=model, feature=self.feature,
            kind=self.kind, own_machine=self.own_machine, tokens_in=read, tokens_out=wrote, tokens_cached=cached,
            estimated=estimated, duration_ms=ms, status=status, error_code=code, rate_version=price.version,
            cost_micros=price.micros, currency=price.currency, trace_id=joins.get("trace"), turn_id=joins.get("turn"),
            run_id=joins.get("run")))


# ── the providers ────────────────────────────────────────────────────────────


class _Metered:
    """A provider with its calls measured. What it is (its name, its size) shows through; another way to call it does
    not, so a call that nobody measures cannot be written by accident."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @property
    def name(self) -> str:
        return self._inner.name

    def __getattr__(self, wanted: str) -> Any:
        if wanted.startswith("_"):
            raise AttributeError(wanted)
        value = getattr(self._inner, wanted)
        if callable(value):
            raise AttributeError(f"{wanted}() of {self._inner.name} is not metered: add it to app/local/usage/meter.py")
        return value

    def _call(self, kind: str, chars_in: int) -> Call:
        provider, _, model = self._inner.name.partition(":")
        address = getattr(self._inner, "url", None)
        # A provider that names no address and is not the pretend one is taken to be outside: that is the careful guess.
        own = on_own_machine(address, model) if isinstance(address, str) else provider == "fake"
        return Call(provider=provider, model=model, own_machine=own, chars_in=chars_in, kind=kind)


class MeteredLLM(_Metered):
    def stream(self, system: str, prompt: str, max_tokens: int = 2048) -> Iterator[str]:
        with self._call(CHAT, len(system) + len(prompt)) as call:
            call.asked([{"role": "system", "content": system}, {"role": "user", "content": prompt}])
            call.permit_from_a_thread()
            for token in self._inner.stream(system, prompt, max_tokens):
                call.wrote(token or "")
                yield token

    def complete(self, system: str, prompt: str, max_tokens: int = 2048) -> str:
        return "".join(self.stream(system, prompt, max_tokens))


class MeteredEmbedding(_Metered):
    @property
    def dim(self) -> int:
        """How long a vector is. The provider may have to ask its model for one to know."""
        if getattr(self._inner, "_dim", 0) is None:
            self.embed(["test"])
        return self._inner.dim

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One row for the whole list, though the model server may be asked once for each text."""
        with self._call(EMBEDDING, sum(map(len, texts))) as call:
            call.permit_from_a_thread()
            return self._inner.embed(texts)


def metered(providers: Mapping[str, Any]) -> dict[str, Any]:
    """The engine's providers with every model that writes and every one that embeds measured."""
    def one(provider: Any) -> Any:
        if hasattr(provider, "embed"):
            return MeteredEmbedding(provider)
        return MeteredLLM(provider) if hasattr(provider, "stream") else provider
    return {role: one(provider) for role, provider in providers.items()}
