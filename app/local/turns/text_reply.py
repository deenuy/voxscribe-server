"""A reply decided by the gate one sentence at a time, for a client that speaks it itself
(VOX-RPL-013, VOX-SAF-001).

The engine's own microphone hands a passed clause to the talker (core's reply stage). Here a decided
sentence leaves the engine as text, so its evaluation is in the gate's ledger before it does. The
rules are the stage's: a refused or replaced sentence is answered with the policy's scripted line
and ends the reply, a gate that fails is a refusal, and the candidate itself is never returned. With VOXSCRIBE_EARLY_CLAUSE=on
the first clause may leave before its sentence is whole; the gate then judges both (voice/opening.py).
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from voxscribe.session.ports import GATE_PASS, GATE_REFUSE, ReplyStream

from app.local.cards import Progress
from app.local.gate_records import ENDED_CATEGORY
from app.local.voice.adapters.gate_policy import (
    CATEGORY_GATE_ERROR,
    CATEGORY_GATE_LEDGER,
    CATEGORY_NO_REPLY,
    TurnGate,
)
from app.local.voice.opening import rest_of

log = logging.getLogger("app.local.turns.text_reply")

# A reply is a few sentences. More than this is cut and not sent: a bounded reply bounds the gate's work.
MAX_SENTENCES = 12

_END: Any = object()

DECISION_PASS = "pass"           # say the sentence as it is
DECISION_REPLACE = "replace"     # a scripted line of the engine's stands in its place


class Late(Progress):
    """Said because the answer had not begun yet (closer.py). It is no part of the answer."""


@dataclass(frozen=True)
class Sentence:
    text: str
    decision: str
    category: str
    told: str | None = None      # the notification it tells, for whoever plays it to report on


class _Ahead:
    """The sentences of a source, each fetched when it is asked for and never before, in one task from beginning to end:
    so that something else can be waited for beside the first."""

    def __init__(self, source: AsyncIterator[str]) -> None:
        self._source = source
        self._wanted: asyncio.Queue[asyncio.Future] = asyncio.Queue()
        self._next: asyncio.Future | None = None
        self._task = asyncio.create_task(self._run(), name="reply-ahead")

    async def _run(self) -> None:
        try:
            while True:
                wanted = await self._wanted.get()
                try:
                    found = await anext(self._source, _END)
                except Exception as exc:  # noqa: BLE001 - raised where it is asked for
                    if not wanted.done():
                        wanted.set_exception(exc)
                    return
                if not wanted.done():
                    wanted.set_result(found)
        finally:
            await self._source.aclose()

    def fetch(self) -> asyncio.Future:
        if self._next is None:
            self._next = asyncio.get_running_loop().create_future()
            self._wanted.put_nowait(self._next)
        return self._next

    def __aiter__(self) -> _Ahead:
        return self

    async def __anext__(self) -> str:
        found = await self.fetch()
        self._next = None
        if found is _END:
            raise StopAsyncIteration
        return found

    async def aclose(self) -> None:
        self._task.cancel()
        await asyncio.wait({self._task})
        if self._next is not None and self._next.done() and not self._next.cancelled():
            self._next.exception()          # looked at


_ENDS_WITH_A_NAME = re.compile(r", ([^\W\d_][\w'’-]*)[.!]\s*$")


def without_second_name(line: str, text: str) -> str:
    """`text` after `line`, without the name that the line has just said: "One moment, Mara." and then not "Mara, the sky is ..."."""
    named = _ENDS_WITH_A_NAME.search(line)
    if named is None or (m := re.match(rf"\s*{re.escape(named[1])}\s*[,:!]\s*(?=\w)", text, re.IGNORECASE)) is None:
        return text
    return text[m.end():m.end() + 1].upper() + text[m.end() + 1:]


class TextReply:
    """One reply. After sentences() has run: `sent` is what the client was given, `decision` and
    `category` are the verdict for the gate records, `failed` says the reply itself broke."""

    def __init__(self, gate: TurnGate, *, user_text: str,
                 receipts: Callable[[], Awaitable[Sequence[str]]],
                 record: Callable[[], Awaitable[bool]], ledger_required: bool,
                 now_ms: Callable[[], int]) -> None:
        self._gate = gate
        self._user_text = user_text
        self._receipts = gate.tools(receipts)
        self._record = record
        self._ledger_required = ledger_required
        self._ledger_down = False
        self._now_ms = now_ms
        self.sent: list[Sentence] = []
        self.decision, self.category = GATE_PASS, "ok"
        self.failed = False
        self.first_sentence_ms: int | None = None

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.sent)

    async def sentences(self, source: Callable[[], Awaitable[ReplyStream]], *, late: tuple[float, Callable[[], Awaitable[str | None]]] | None = None
                        ) -> AsyncIterator[Sentence]:
        """The reply `source` starts, each sentence as soon as it is decided and on record. `late`: after so many seconds without a first
        sentence, what that call gives is said before it. Nothing of the reply has been put to the gate by then."""
        stream = ahead = begun = None
        try:
            if late is None:
                stream = await source()
            else:
                begun = asyncio.create_task(source(), name="reply-begins")
                until = asyncio.get_running_loop().time() + late[0]
                if (await asyncio.wait({begun}, timeout=late[0]))[0]:
                    stream = begun.result()
                    ahead = _Ahead(stream.sentences)
                    first = {f for f in (ahead.fetch(), getattr(stream, "opening", None)) if f is not None}
                    came = (await asyncio.wait(first, timeout=max(0.0, until - asyncio.get_running_loop().time()), return_when=asyncio.FIRST_COMPLETED))[0]
                else:
                    came = False
                if not came and (line := await late[1]()) and (said := await self._before(line)) is not None:
                    yield said
                if stream is None:
                    stream = await begun
            begins = getattr(stream, "opening", None)
            sentences = ahead or (stream.sentences if begins is None else (ahead := _Ahead(stream.sentences)))
            clause = await self._opening(ahead, begins) if begins is not None else None
            if clause is not None:
                self.first_sentence_ms = self._now_ms()
                self.sent.append(Sentence(clause, DECISION_PASS, "ok"))
                yield self.sent[-1]
            async for text in sentences:
                if self.first_sentence_ms is None:
                    self.first_sentence_ms = self._now_ms()
                    text = without_second_name(self.text, text)
                if len(self.sent) >= MAX_SENTENCES:
                    break
                sentence = await self._decide(text)         # the whole of it, and also the clause that was said
                if clause is not None and sentence.decision == DECISION_PASS:
                    left, clause = rest_of(text, clause), None
                    if left is None:
                        log.warning("turn: the answer went on with another sentence than it began with")
                    elif not any(c.isalnum() for c in left):
                        continue
                    else:
                        sentence = replace(sentence, text=left)
                self.sent.append(sentence)
                yield sentence
                if sentence.decision != DECISION_PASS:
                    return
        except Exception as exc:  # noqa: BLE001 - fail closed: the model's text is not returned
            log.error("turn: the reply failed, fail-closed line used error=%s", type(exc).__name__)
            self.failed = True
            self._gate.scripted(self._gate.fail_closed_phrase)      # on record
            last = self._closed(ENDED_CATEGORY["failed"])
        else:
            if any(not isinstance(s.text, Late) for s in self.sent):
                return
            last = self._no_reply(stream.fallback)
        finally:
            if begun is not None and stream is None:            # stopped before the reply began
                begun.cancel()
                await asyncio.wait({begun})
                stream = begun.result() if not begun.cancelled() and begun.exception() is None else None
            if ahead is not None:
                await ahead.aclose()
            aclose = getattr(getattr(stream, "sentences", None), "aclose", None)
            if aclose is not None:
                await aclose()               # stops the reply model when the reply ended early
        if last is not None:
            await self._on_record()
            self.sent.append(last)
            yield last

    async def scripted(self, line: str) -> Sentence | None:
        """One fixed line of the engine's, if the gate passes it; None otherwise and nothing is
        said (VOX-RPL-012)."""
        if self._gate.scripted(line) is None:
            self.decision, self.category = GATE_REFUSE, self._gate.events[-1].category
            return None
        if not await self._on_record() and self._ledger_required:
            self.decision, self.category = GATE_REFUSE, CATEGORY_GATE_LEDGER
            return None
        sentence = Sentence(line, DECISION_PASS, "ok")
        self.sent.append(sentence)
        return sentence

    # ------------------------------------------------------------------ internals

    async def _before(self, line: str) -> Sentence | None:
        """A line before the reply, if the gate passes it. What becomes of the reply is not decided by it."""
        verdict = self.decision, self.category
        said = await self.scripted(Late(line))
        self.decision, self.category = verdict
        return said

    async def _opening(self, ahead: _Ahead, begins: asyncio.Future[str]) -> str | None:
        """The first clause, when it is ready before its sentence and the gate passes it. A clause that the gate does not
        pass is not replaced: its sentence is judged when it is whole."""
        first = ahead.fetch()
        await asyncio.wait({first, begins}, return_when=asyncio.FIRST_COMPLETED)
        if first.done() or not begins.done():
            return None
        clause = begins.result()
        try:
            if self._gate.needs_session_tools(clause) or self._gate.check(clause, (), user_text=self._user_text).decision != GATE_PASS:
                return None
        except Exception:  # noqa: BLE001 - journalled by the gate; the whole sentence fails closed in its turn
            return None
        return clause if await self._on_record() or not self._ledger_required else None

    async def _decide(self, text: str) -> Sentence:
        try:
            tools = await self._receipts() if self._gate.needs_session_tools(text) else ()
            verdict = self._gate.check(text, tools, user_text=self._user_text)
        except Exception:  # noqa: BLE001 - journalled by the gate; fail closed
            sentence = self._closed(self._gate.events[-1].category if self._gate.events
                                    else CATEGORY_GATE_ERROR)
        else:
            if verdict.decision == GATE_PASS:
                sentence = Sentence(text, DECISION_PASS, "ok")
            else:
                self.decision, self.category = verdict.decision, verdict.category
                sentence = Sentence(verdict.replacement or self._gate.fail_closed_phrase,
                                    DECISION_REPLACE, verdict.category)
        if not await self._on_record() and self._ledger_required:
            return self._closed(CATEGORY_GATE_LEDGER)
        return sentence

    def _closed(self, category: str) -> Sentence:
        """The policy's fail-closed line."""
        self.decision, self.category = GATE_REFUSE, category
        return Sentence(self._gate.fail_closed_phrase, DECISION_REPLACE, category)

    def _no_reply(self, fallback: str) -> Sentence | None:
        """The source yielded nothing: its scripted line, recorded as the no-reply line and never
        as a reply that passed. None for a route that has nothing to say."""
        if not fallback:
            return None
        text, self.decision, self.category = self._gate.fallback(fallback)
        if not text:
            return self._closed(self.category)
        return Sentence(text, DECISION_REPLACE, CATEGORY_NO_REPLY)

    async def _on_record(self) -> bool:
        """The evaluations so far are in the ledger. After one failure the rest wait for the end
        of the reply, where one more write is tried: the person does not wait on a database that
        is down once per sentence."""
        if self._ledger_down:
            return False
        write = asyncio.ensure_future(self._record())
        try:
            written = await asyncio.shield(write)
        except asyncio.CancelledError:
            await write                      # or the end of the reply would write the rows twice
            raise
        self._ledger_down = not written
        return written
