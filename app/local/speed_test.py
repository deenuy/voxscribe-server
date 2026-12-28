"""A short, always equal test of the reply model, on the path that every answer takes.

It asks one harmless question with the instructions that a reply carries, so what it measures is what a person waits for,
and what the model server keeps ready for the next reply stays of use. It is bounded in length and in time, only one runs,
and it gives way: it starts when nobody is talking to the assistant and stops when somebody begins. Nothing is spoken, no
conversation is written, and the answer is thrown away as it comes. The ledger counts it as `speed_test`.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Literal

from app.local import events, reply_chain, tenancy
from app.local.errors import EngineError
from app.local.usage.answers import FAILED, Answer
from app.local.usage.features import doing
from app.local.voice import expression, replying

log = logging.getLogger(__name__)

QUESTION = "Count from one to forty in words, with a comma between them. Say nothing else."
OPTIONS = {"temperature": 0, "seed": 1, "num_predict": 96}
AT_MOST_S = 60.0                # reading a model into memory included
QUIET_S, WAIT_S = 3.0, 10.0     # nobody has talked for this long, and how long to wait for that

State = Literal["waiting", "running", "done", "cancelled", "gave_way", "timed_out", "failed"]
UNDER_WAY = ("waiting", "running")


@dataclass
class SpeedTest:
    person: str | None
    answer: Answer
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    state: State = "waiting"
    task: asyncio.Task | None = None

    @property
    def under_way(self) -> bool:
        return self.state in UNDER_WAY

    def now(self, state: State) -> None:
        self.state = state
        self.tell()

    def tell(self) -> None:
        events.publish("runtime.activity", {"of": "test", "id": self.id, "state": self.state})


def newest(app) -> SpeedTest | None:
    """The last test of the person who asks."""
    test = getattr(app.state, "speed_test", None)
    return test if test is not None and test.person == tenancy.current_tenant() else None


def start(app) -> SpeedTest:
    """Begin a test, or give back the one that this person has under way."""
    running = getattr(app.state, "speed_test", None)
    if running is not None and running.under_way:
        if running.person != tenancy.current_tenant():
            raise EngineError("test_in_progress", "somebody else is testing the speed at this moment", 409)
        return running
    model, _mode = reply_chain.reply_settings(app.state.settings)
    test = SpeedTest(tenancy.current_tenant(), Answer(model))
    test.answer.changed = lambda answer: test.tell() if answer.state == "writing" else None
    app.state.speed_test = test
    test.task = asyncio.create_task(_run(app, test), name="speed-test")
    return test


async def cancel(app) -> SpeedTest | None:
    test = newest(app)
    if test is not None and test.under_way:
        await _end(test)
    return test


async def stop(app) -> None:
    """The engine goes down."""
    test = getattr(app.state, "speed_test", None)
    if test is not None:
        await _end(test)


async def _end(test: SpeedTest) -> None:
    if test.task is not None:
        test.task.cancel()
        await asyncio.gather(test.task, return_exceptions=True)
    if test.under_way:                          # cancelled before its first step
        test.now("cancelled")


async def _run(app, test: SpeedTest) -> None:
    parts: list[asyncio.Task] = []
    try:
        if not await replying.quiet(app, for_s=QUIET_S, at_most_s=WAIT_S):
            return test.now("gave_way")
        test.now("running")
        asked = asyncio.create_task(_ask(app, test))
        parts = [asked, asyncio.create_task(replying.until_heard())]
        over, _ = await asyncio.wait(parts, timeout=AT_MOST_S, return_when=asyncio.FIRST_COMPLETED)
        if asked in over:
            outcome: State = "failed" if asked.exception() or test.answer.state == FAILED else "done"
        else:
            outcome = "gave_way" if over else "timed_out"
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except Exception as exc:  # noqa: BLE001 - said as a state
        log.warning("speed-test: error=%s", type(exc).__name__)
        outcome = "failed"
    finally:
        for part in parts:
            part.cancel()
        await asyncio.gather(*parts, return_exceptions=True)    # the figures are complete when the call is closed
        if test.under_way:
            test.now(outcome)


async def _ask(app, test: SpeedTest) -> None:
    from app.local.llm_adapter import stream_reply
    from app.local.voice.adapters.gate_policy import resolve_mode

    settings = app.state.settings
    register = expression.resolve_expressiveness(getattr(settings, "voice_expressiveness", None), resolve_mode(None, settings))
    nobody = SimpleNamespace(assistant_name="", persona_label="", system_prompt="")
    with doing("speed_test"):
        async for _ in stream_reply(QUESTION, model=test.answer.model, recency_note="", options=OPTIONS, answer=test.answer,
                                    system_prompt=reply_chain.talker_system_prompt(settings, nobody, register)):
            pass
