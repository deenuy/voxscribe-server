"""A reply decided by the gate one sentence at a time, for a client that speaks it itself
(VOX-RPL-013, VOX-SAF-001).

The engine's own microphone hands a passed clause to the talker (core's reply stage). Here a decided
sentence leaves the engine as text, so its evaluation is in the gate's ledger before it does. The
rules are the stage's: a refused or replaced sentence is answered with the policy's scripted line
and ends the reply, a gate that fails is a refusal, and the candidate itself is never returned.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass

from voxscribe.session.ports import GATE_PASS, GATE_REFUSE, ReplyStream

from app.local.gate_records import ENDED_CATEGORY
from app.local.voice.adapters.gate_policy import (
    CATEGORY_GATE_ERROR,
    CATEGORY_GATE_LEDGER,
    CATEGORY_NO_REPLY,
    TurnGate,
)

log = logging.getLogger("app.local.turns.text_reply")

# A reply is a few sentences. More than this is cut and not sent: a bounded reply bounds the gate's work.
MAX_SENTENCES = 12

DECISION_PASS = "pass"           # say the sentence as it is
DECISION_REPLACE = "replace"     # a scripted line of the engine's stands in its place


@dataclass(frozen=True)
class Sentence:
    text: str
    decision: str
    category: str
    told: str | None = None      # the notification it tells, for whoever plays it to report on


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

    async def sentences(self, source: Callable[[], Awaitable[ReplyStream]]
                        ) -> AsyncIterator[Sentence]:
        """The reply `source` starts, each sentence as soon as it is decided and on record."""
        stream = None
        try:
            stream = await source()
            async for text in stream.sentences:
                if self.first_sentence_ms is None:
                    self.first_sentence_ms = self._now_ms()
                if len(self.sent) >= MAX_SENTENCES:
                    break
                sentence = await self._decide(text)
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
            if self.sent:
                return
            last = self._no_reply(stream.fallback)
        finally:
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
