"""Never silent while an answer is owed: the lines that lie ready as sound, and the voice that is made ready while the person talks."""
from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace

import numpy as np
import pytest

from app.local.voice.adapters import mlx_memory
from app.local.voice.host import StreamClock, VoiceConfig
from app.local.voice_client import waiting
from tests.voice.unit.fakes import FakeTalker

from .fake_engine import FakeEngine, says
from .test_client_host import client_host, converse

LINE = 321                                  # samples of a held line: no answer has so many
pytestmark = pytest.mark.usefixtures("soon")


@pytest.fixture
def soon(monkeypatch):
    monkeypatch.setattr(waiting, "FIRST_S", 0.15)
    monkeypatch.setattr(waiting, "AGAIN_S", 0.7)


class Slow(FakeTalker):
    """A voice whose model was pushed out of memory: its first sound takes `after_s`."""

    def __init__(self, after_s: float, *, ready: bool = True) -> None:
        super().__init__()
        self.after_s, self.touched = after_s, 0
        self.lines = {t: np.zeros(LINE, dtype=np.float32) for t in waiting.LINES.values()} if ready else {}

    async def synthesize(self, text: str) -> np.ndarray:
        await asyncio.sleep(self.after_s)
        return await super().synthesize(text)

    async def touch(self) -> None:
        self.touched += 1

    async def line(self, text: str) -> np.ndarray:
        return self.lines.setdefault(text, np.zeros(LINE, dtype=np.float32))

    def held(self, text: str):
        return self.lines.get(text)


async def _talk(talker, heard=("how are you",)):
    async with FakeEngine(*[says("Here it is.") for _ in heard]) as engine:
        host, ports, capture, _ = client_host(engine, list(heard), talker=talker, config=VoiceConfig(max_turns=len(heard)),
                                              clock=StreamClock(mono=lambda: int(time.monotonic() * 1000)))
        await converse(host, capture)
    return ports.audio_out.played


@pytest.mark.parametrize("after_s,lines", [(0.0, 0), (0.4, 1), (1.1, 2), (1.6, 2)])
async def test_a_voice_that_takes_long_is_covered_by_a_line_that_is_there(after_s, lines):
    played = await _talk(Slow(after_s))
    assert played.count(LINE) == lines and played[-1] != LINE
    assert played[:lines] == [LINE] * lines             # first the line, then the answer


async def test_without_a_line_that_lies_ready_the_voice_is_not_asked_for_one():
    talker = Slow(0.4, ready=False)
    talker.touch = None
    played = await _talk(talker)
    assert LINE not in played and played


async def test_the_voice_works_as_soon_as_the_person_talks_and_the_lines_are_made():
    talker, speech = Slow(0.0, ready=False), SimpleNamespace(speaking=False)
    ready = asyncio.create_task(waiting.beforehand(SimpleNamespace(speech=speech, talker=talker)))
    await asyncio.sleep(0.15)
    assert talker.touched == 0 and not ready.done()
    speech.speaking = True
    await asyncio.wait_for(ready, 2)
    assert talker.touched == 1 and set(talker.lines) == set(waiting.LINES.values())


async def test_the_log_says_how_long_the_voice_took_and_no_word(monkeypatch, caplog):
    monkeypatch.setattr(mlx_memory, "share", lambda: mlx_memory.Share(3000, 2500, 2400, 2300))
    monkeypatch.setattr(mlx_memory, "pressure", lambda: 2)
    monkeypatch.setattr(waiting, "SLOW_MS", 100)
    with caplog.at_level(logging.INFO, logger="app.local.voice_client"):
        await _talk(Slow(0.4))
    line = next(r for r in caplog.records if "model_out_mb" in r.getMessage())
    assert line.levelno == logging.WARNING and "out_mb=2500" in line.getMessage() and "model_out_mb=2300 pressure=2" in line.getMessage()
    assert "Here it is" not in caplog.text


def test_memory_that_cannot_be_held_or_measured_stops_nothing(monkeypatch):
    monkeypatch.setattr(mlx_memory.sys, "platform", "linux")
    assert mlx_memory.share() is None and mlx_memory.pressure() is None and mlx_memory.wire(0) == 0


@pytest.mark.parametrize("most,asked_gb,held_mb", [(16 * 1024 ** 3, 3.0, 3072), (4 * 1024 ** 3, 3.0, 2048)])
def test_so_much_of_the_model_is_held_and_never_more_than_half(monkeypatch, most, asked_gb, held_mb):
    core, asked = SimpleNamespace(device_info=lambda: {"max_recommended_working_set_size": most}), []
    core.set_wired_limit = asked.append
    monkeypatch.setitem(__import__("sys").modules, "mlx", SimpleNamespace(core=core))
    monkeypatch.setitem(__import__("sys").modules, "mlx.core", core)
    assert mlx_memory.wire(asked_gb) == held_mb and asked == [held_mb * 1024 ** 2]
    core.set_wired_limit = lambda _n: (_ for _ in ()).throw(ValueError("too much"))
    assert mlx_memory.wire(asked_gb) == 0
