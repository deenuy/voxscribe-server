"""The calls of a model for Ask: text, or a shape that is checked.

Text of a book, a recording or a calendar goes to a model on this machine and to no other: an address or a model that
is not here is refused before anything is sent (agents/models.py is_local). Every call is measured (usage/meter.py,
feature "ask"), has a time limit that its caller works out from what is left, and waits while the assistant is
answering somebody, because the voice comes first.

ask_json with its one repair is from Bookhound's llm/models.py (Apache License 2.0, see app/local/ask/__init__.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.local.agents.models import (
    BAD_ANSWER,
    NOT_LOCAL,
    RESERVED,
    LocalModel,
    ModelFailed,
    is_local,
)
from app.local.ask import prompts
from app.local.config import same_model
from app.local.observability import trace as traces
from app.local.usage import meter
from app.local.usage.features import doing
from app.local.voice import replying

log = logging.getLogger("app.local.ask.models")

T = TypeVar("T", bound=BaseModel)
TIMED_OUT, UNREACHABLE = "timed_out", "unreachable"
SHAPE_TOKENS, ANSWER_TOKENS = 1536, 1536
REPAIR_S = 5.0
QUIET_S, GIVE_WAY_S = 3.0, 20.0         # the person has said nothing for so long; the longest a call waits for that


class Models:
    def __init__(self, app) -> None:
        settings = app.state.settings
        self._app, self._settings = app, settings
        self.offline = settings.providers == "fake"
        self.writer = settings.ask_model or settings.llm_model
        self.checker = settings.ask_check_model or self.writer
        self._local = LocalModel(settings)
        self._url = settings.ollama_host if "://" in settings.ollama_host else f"http://{settings.ollama_host}"
        self.transport: httpx.AsyncBaseTransport | None = None

    async def ask_json(self, purpose: str, shape: type[T], system: str, user: str, *, timeout_s: float, form: dict | None = None) -> T:
        """An answer in this shape, with one repair attempt that shows the model its own error. Raises ModelFailed, or
        ValidationError when both were wrong."""
        until = time.monotonic() + timeout_s
        model, form = self.checker if purpose == "verify" else self.writer, form or shape.model_json_schema()
        messages = [{"role": "system", "content": f"{system}\nReply with JSON that matches this schema:\n{json.dumps(form)}"},
                    {"role": "user", "content": user}]
        for attempt in (1, 2):
            text = await self._shaped(purpose, model, messages, form, until)
            try:
                return shape.model_validate_json(re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip())
            except ValidationError as exc:
                if attempt == 2 or until - time.monotonic() < REPAIR_S:     # never again past the time that is left
                    raise
                wrong = "; ".join(f"{'.'.join(map(str, p['loc'])) or 'answer'}: {p['type']}" for p in exc.errors(include_input=False)[:5])
            messages += [{"role": "assistant", "content": text}, {"role": "user", "content": f"That was not valid: {wrong}. Reply with corrected JSON only."}]
        raise AssertionError("unreachable")

    async def _shaped(self, purpose: str, model: str, messages: list[dict], form: dict, until: float) -> str:
        await self._give_way(until)
        left, began, trace, step = _left(until), traces.now_ms(), traces.current(), {}
        try:
            async with asyncio.timeout(left):
                with doing("ask"):
                    done = await self._local.complete(model, messages, max_tokens=SHAPE_TOKENS, timeout_s=left, form=form)
            step = {"tokens_in": done.tokens_in, "tokens_out": done.tokens_out}
            return done.text
        except TimeoutError:
            step = {"status": "failed", "error_code": TIMED_OUT}
            raise ModelFailed(TIMED_OUT) from None
        except ModelFailed as exc:
            step = {"status": "failed", "error_code": exc.code}
            raise
        except asyncio.CancelledError:
            step = {"status": "stopped"}
            raise
        finally:
            if trace is not None:
                trace.instructions_version = prompts.label(purpose)
                trace.model_call(model, duration_ms=traces.now_ms() - began, **step)

    async def stream_text(self, purpose: str, system: str, user: str, *, timeout_s: float) -> AsyncIterator[str]:
        """The words as they are written. Raises ModelFailed; with `timed_out` what came until then has been given."""
        until, model = time.monotonic() + timeout_s, self.writer
        if not is_local(self._url, model):
            raise ModelFailed(NOT_LOCAL)
        if same_model(model, self._settings.voice_reply_model):
            raise ModelFailed(RESERVED)
        await self._give_way(until)
        body = {"model": model, "stream": True, "think": False, "keep_alive": self._settings.llm_keep_alive,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "options": {"temperature": 0.1, "num_ctx": self._settings.llm_num_ctx, "num_predict": ANSWER_TOKENS}}
        if (trace := traces.current()) is not None:
            trace.instructions_version = prompts.label(purpose)
        left = _left(until)
        try:
            with doing("ask"):          # only around what does not yield
                call = meter.Call(provider="ollama", model=model, own_machine=True, timeout_s=left, chars_in=len(system) + len(user))
            with call:
                async with httpx.AsyncClient(timeout=left, transport=self.transport, trust_env=False) as client:
                    # The whole answer has the limit, not each word: a slow model gives one now and then.
                    async with asyncio.timeout(left):
                        reply = await client.send(client.build_request("POST", f"{self._url.rstrip('/')}/api/chat", json=body), stream=True)
                    try:
                        if reply.status_code != 200:
                            call.code = f"status_{reply.status_code}"
                            raise ModelFailed(call.code)
                        lines = reply.aiter_lines()
                        while True:
                            try:
                                async with asyncio.timeout(_left(until)):
                                    line = await anext(lines)
                            except StopAsyncIteration:
                                call.cut_off()
                                return
                            said = json.loads(line) if line.strip() else {}
                            if word := (said.get("message") or {}).get("content"):
                                call.wrote(word)
                                yield word
                            if said.get("done"):
                                call.counted(said.get("prompt_eval_count"), said.get("eval_count"))
                                return
                    finally:
                        await reply.aclose()
        except (TimeoutError, httpx.TimeoutException):
            raise ModelFailed(TIMED_OUT) from None
        except httpx.HTTPError:
            raise ModelFailed(UNREACHABLE) from None
        except ValueError:                          # a line that is not JSON
            raise ModelFailed(BAD_ANSWER) from None

    async def _give_way(self, until: float) -> None:
        """Not begun while a person is talking with the assistant: both models share one processor, and a call that
        has begun cannot be paused. It costs the answer some of its time, and never all of it."""
        await replying.quiet(self._app, for_s=QUIET_S, at_most_s=min(GIVE_WAY_S, _left(until) / 2))


def _left(until: float) -> float:
    return max(0.05, until - time.monotonic())
