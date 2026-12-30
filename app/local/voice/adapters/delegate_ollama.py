"""Delegate over the reply chain: a talker that answers at once and a thinker on the delegate lane.

The routing of a turn (rules first, then the reply model) is app/local/turns/router.py, shared with
the route a voice client elsewhere uses. This adapter adds the reply model's side of it.
`speculate` starts the reply model on the turn's text before the final recognizer flush, so
token generation overlaps it; the host keeps or cancels it with its drift rule. `warm` keeps the
model and its instructions loaded. `_think` is the background worker. After a barge-in the host
passes `system_note` (voice/barge_in.py), which reaches the reply model's system prompt.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Sequence

from app.local import assembled, cards, epoch, reply_chain
from app.local.turns import one
from app.local.turns.router import TASK_EVENT, TurnRouter, session_persona, session_register
from app.local.usage.features import doing
from app.local.voice import delegate_lane as dl
from app.local.voice import expression
from app.local.voice.delegate_lane import DelegateTask
from app.local.voice.host import current_session

__all__ = ["TASK_EVENT", "OllamaDelegate"]

log = logging.getLogger("app.local.voice.delegate")


class OllamaDelegate(TurnRouter):
    _warm_as: tuple[str, str, str] | None = None     # name, label, register last used

    @staticmethod
    def _instructions_of(session) -> tuple[str, str, str]:
        return (session.settings.assistant_name or "", session.settings.persona_label or "",
                session.expressiveness)

    def is_warm_as(self, session) -> bool:
        """Whether the last warm() read the instructions this session's replies carry."""
        return self._warm_as == self._instructions_of(session)

    async def warm(self) -> None:
        """One-token request that carries the instructions a reply will carry, so the server has
        the reply model loaded and those instructions already read: the first reply then reads
        only the person's words. The request used to carry no instructions at all.

        Inside a session the instructions are that session's (its assistant name and register),
        and they are remembered for the requests made between sessions. Only the name, the
        persona label and the register are kept (validated labels): the owner's own text comes last in the instructions and is read with
        the first reply, so nothing of one tenant's is sent on behalf of the next."""
        from types import SimpleNamespace

        from app.local.llm_adapter import stream_reply
        from app.local.voice.adapters.gate_policy import resolve_mode
        from app.local.voice.replying import for_nobody

        try:
            log.debug("voice delegate: warming reply model=%s", self.model)
            if (session := current_session()) is not None:
                self._warm_as = self._instructions_of(session)
            name, label, register = self._warm_as or ("", "", expression.resolve_expressiveness(
                getattr(self._settings, "voice_expressiveness", None),
                resolve_mode(None, self._settings)))
            persona = SimpleNamespace(assistant_name=name, persona_label=label,
                                      system_prompt="")
            with doing("warm_up"), for_nobody():
                async for _ in stream_reply(
                        "hi", model=self.model, recency_note="",
                        system_prompt=reply_chain.talker_system_prompt(self._settings, persona,
                                                                       register)):
                    break
            log.debug("voice delegate: reply model warmed model=%s", self.model)
        except Exception:
            log.debug("voice delegate: prewarm failed (non-critical) model=%s", self.model)

    def speculate(self, partial_text: str, history: Sequence[dict] | None) -> _Speculation:
        from app.local.llm_adapter import stream_reply

        beside = one.beside(self._app, getattr(current_session(), "session_id", None))
        return _Speculation(stream_reply(
            partial_text, model=self.model, history=[*assembled.as_messages(beside), *(history or ())] or None,
            system_prompt=reply_chain.talker_system_prompt(self._settings, session_persona(),
                                                           session_register()),
            recency_note=reply_chain.recency_note(self._settings, session_register())), beside)

    # ------------------------------------------------------------------ thinker

    async def _think(self, task: DelegateTask) -> str:
        """The thinker: the only place a tool is called. Today its one tool is web search."""
        history = self._contexts.pop(task.task_id, None)
        # Its cards are its own, not those of the turn that asked: they go with the sentences, whichever turn says them.
        with cards.collecting() as self._shown[task.task_id]:
            if one.is_work(self._app, task.request, task.session_id):      # more than one search answers it: the answer graph of Ask
                return await one.think(self._app, task.request, task.session_id, task.turn_id)
            return await asyncio.wait_for(reply_chain.search_answer(
                self._app, task.session_id, task.request, dl.request_topic(task.request),
                task_id=task.task_id, turn_id=task.turn_id, history=history, persona=session_persona(),
                expressiveness=session_register()), dl.THINKER_TIMEOUT_S)


class _Speculation:
    """Reads a token stream into a buffer in the background; iterate to replay, or cancel."""

    def __init__(self, source: AsyncIterator[str], beside: tuple[tuple[str, str], ...] = ()) -> None:
        self.beside = beside            # the turns of other conversations that it was given
        self.epoch = epoch.now()        # what was forgotten since is in it: then it is not used
        self._q: asyncio.Queue[str | None] = asyncio.Queue()
        self._task = asyncio.create_task(self._drain(source), name="reply-speculation")

    async def _drain(self, source: AsyncIterator[str]) -> None:
        with contextlib.suppress(Exception):
            async for token in source:
                await self._q.put(token)
        await self._q.put(None)

    def cancel(self) -> None:
        self._task.cancel()
        while not self._q.empty():
            self._q.get_nowait()

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        token = await self._q.get()
        if token is None:
            raise StopAsyncIteration
        return token
