"""How loud each of the two is, told beside a conversation. Made-up sound."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from app.local.voice_client import levels as levels_mod
from app.local.voice_client.levels import Levels, level

RATE = 16_000


def tone(loud: float, n: int = 1280) -> np.ndarray:
    return (loud * np.sin(np.arange(n) / 5)).astype(np.float32)


class In:
    sample_rate, echo_cancelled = RATE, True

    def __init__(self):
        self.q, self.muted, self.gone = asyncio.Queue(), False, False

    def subscribe(self):
        return self.q

    def unsubscribe(self, q):
        self.gone = q is self.q

    def capture_muted(self):
        return self.muted


class Out:
    is_playing, playing = False, tone(0.3)

    def playback_ref(self):
        return self.playing


@pytest.fixture
async def meter():
    mic, speaker, told = In(), Out(), []
    state = SimpleNamespace(mic=mic, speaker=speaker, told=told, off=False)
    levels = Levels(SimpleNamespace(audio_in=mic, audio_out=speaker), lambda kind, data: told.append((kind, data)), muted=lambda: state.off, every_s=0.005)
    levels.start()
    yield state
    await levels.stop()
    assert mic.gone                                                         # nothing goes on listening after the conversation


async def told(meter, n=1):
    async with asyncio.timeout(2):
        while len(meter.told) < n:
            await asyncio.sleep(0.002)
    kind, data = meter.told[n - 1]
    assert kind == "wake.level" and set(data) == {"you", "vox"}
    return data


def test_loudness_goes_from_nothing_to_full_and_takes_any_sound():
    steps = [level(tone(a)) for a in (0.0, 0.001, 0.01, 0.1, 1.0)]
    assert steps == sorted(steps) and steps[0] == 0.0 and steps[-1] == 1.0
    assert level(np.zeros(0)) == 0.0 == level(np.full(8, np.nan, dtype=np.float32))


async def test_each_of_the_two_is_told_apart(meter):
    meter.mic.q.put_nowait(tone(0.2))
    assert (data := await told(meter))["you"] > 0.5 and data["vox"] == 0.0
    await asyncio.sleep(0.03)
    before = len(meter.told)
    meter.speaker.is_playing = True
    assert (data := await told(meter, before + 1))["vox"] > 0.5 and data["you"] == 0.0


async def test_silence_is_said_once(meter):
    meter.mic.q.put_nowait(tone(0.2))
    await told(meter, 2)
    await asyncio.sleep(0.05)
    assert [d["you"] > 0 for _, d in meter.told] == [True, False]


@pytest.mark.parametrize("why", ["off", "muted", "echo"])
async def test_the_persons_part_is_empty_when_the_microphone_is_off_or_hears_the_assistant(meter, why):
    meter.off, meter.mic.muted = why == "off", why == "muted"
    meter.speaker.is_playing = True
    if why == "echo":
        meter.mic.echo_cancelled = False
    meter.mic.q.put_nowait(tone(0.4))
    assert (await told(meter))["you"] == 0.0


async def test_a_fault_ends_the_picture_only(meter, monkeypatch):
    said = []
    monkeypatch.setattr(levels_mod.log, "warning", lambda line, *args: said.append(line % args))
    meter.speaker.playback_ref = lambda: 1 / 0
    meter.speaker.is_playing = True
    await asyncio.sleep(0.05)
    assert meter.told == [] and said == ["voice levels: stopped error=ZeroDivisionError"]
