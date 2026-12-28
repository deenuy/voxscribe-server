"""A machine with no microphone is a named state, not a crash loop (VOX-WAK-011, PL83).

Found on a desktop machine with no input device: the voice host failed to open capture, reset
after one second and failed again, for ever. Each round asked the reply model to warm, said the
device was armed in between, and the log named no cause.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from app.local import audio_engine as ae
from app.local.log_redaction import trace_lines
from app.local.voice import host as host_mod
from app.local.voice.adapters.audio_portaudio import PortAudioIn
from app.local.voice.capture_watchdog import CaptureHealth, CaptureWatchdog
from app.local.voice.host import (
    NO_MICROPHONE,
    NO_SOUND,
    NO_SPEAKER,
    DeviceUnavailable,
    VoiceConfig,
    VoiceHost,
    WakeState,
)

from .fakes import EndlessQueue, FakeAudioIn, FakeDelegate, fake_ports


class CountingDelegate(FakeDelegate):
    def __init__(self) -> None:
        super().__init__()
        self.warms = 0

    async def warm(self) -> None:
        self.warms += 1


class MicMayBeMissing(FakeAudioIn):
    def __init__(self, missing: int, error: Exception | None = None) -> None:
        super().__init__()
        self.missing = missing
        self.error = error or DeviceUnavailable(NO_MICROPHONE)

    async def start(self) -> None:
        self.starts += 1
        if self.starts <= self.missing:
            raise self.error

    def subscribe(self):
        return EndlessQueue()


async def _until(cond, timeout: float = 5.0) -> bool:
    end = asyncio.get_running_loop().time() + timeout
    while not cond() and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.005)
    return bool(cond())


def _host(audio_in, seen):
    ports = fake_ports(audio_in=audio_in, delegate=CountingDelegate())
    return VoiceHost(VoiceConfig(keep_warm_s=0), ports=ports,
                     publish=lambda kind, data: seen.append((kind, data))), ports


async def test_no_microphone_is_said_once_and_asks_no_model(monkeypatch, caplog):
    monkeypatch.setattr(host_mod, "DEVICE_RETRY_S", 0.01)
    caplog.set_level(logging.INFO, logger="app.local")
    seen: list = []
    audio = MicMayBeMissing(missing=10**9)
    host, ports = _host(audio, seen)
    host.start()
    try:
        assert await _until(lambda: audio.starts >= 6)
        assert host.state is WakeState.ERROR
        assert host.snapshot()["problem"] == NO_MICROPHONE
        assert ports.delegate.warms == 0
        states = [d["state"] for k, d in seen if k == "wake_state"]
        assert states == ["error"]                       # said once, and never "armed"
        warned = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert len(warned) == 1 and NO_MICROPHONE in warned[0].getMessage()
    finally:
        await host.stop()


async def test_a_microphone_that_appears_is_used_without_a_restart(monkeypatch):
    monkeypatch.setattr(host_mod, "DEVICE_RETRY_S", 0.01)
    seen: list = []
    host, ports = _host(MicMayBeMissing(missing=3), seen)
    host.start()
    try:
        assert await _until(lambda: host.state is WakeState.ARMED
                            and ports.delegate.warms == 1)
        assert "problem" not in host.snapshot()
        states = [d["state"] for k, d in seen if k == "wake_state"]
        assert states[0] == "error" and states[-1] == "armed"
    finally:
        await host.stop()


async def test_turned_off_while_the_microphone_is_missing_it_stays_off(monkeypatch):
    monkeypatch.setattr(host_mod, "DEVICE_RETRY_S", 0.01)
    audio = MicMayBeMissing(missing=10**9)
    host, _ = _host(audio, [])
    host.start()
    try:
        assert await _until(lambda: host.state is WakeState.ERROR)
        assert host.disarm()
        await asyncio.sleep(0.05)
        tried = audio.starts
        await asyncio.sleep(0.1)
        assert host.state is WakeState.OFF and audio.starts == tried
        assert host.arm() and host.state is WakeState.ERROR    # still nothing hears the person
    finally:
        await host.stop()


async def test_other_failures_wait_longer_each_time(monkeypatch):
    waits: list[float] = []
    real_sleep = asyncio.sleep

    async def sleep(s, *a):
        if s >= host_mod.CRASH_RESET_S:
            waits.append(s)
            s = 0
        await real_sleep(s)

    monkeypatch.setattr(host_mod.asyncio, "sleep", sleep)
    audio = MicMayBeMissing(missing=10**9, error=RuntimeError("boom"))
    host, ports = _host(audio, [])
    host.start()
    try:
        assert await _until(lambda: len(waits) >= 8)
        assert waits[:8] == [1, 2, 4, 8, 16, 32, 60, 60]
        assert ports.delegate.warms == 0
    finally:
        await host.stop()


async def test_a_stream_that_goes_silent_is_never_shown_as_armed():
    seen: list = []
    host, _ = _host(FakeAudioIn(), seen)
    host.set_state(WakeState.ARMED)
    host.on_capture_health(CaptureHealth("silence", "reopened"))
    assert host.state is WakeState.ERROR and host.snapshot()["problem"] == NO_SOUND
    host.on_capture_health(CaptureHealth("silence", "reopen_failed"))
    assert host.snapshot()["problem"] == NO_MICROPHONE
    host.on_capture_health(CaptureHealth("silence", "restored"))
    assert host.state is WakeState.ARMED and "problem" not in host.snapshot()


async def test_the_watchdog_says_when_sound_is_back():
    now = [0.0]
    events: list = []

    class Engine:
        capture_rate, capture_device, started = 16_000, 0, True

        async def reopen_stream(self, reason):
            return True

    dog = CaptureWatchdog(Engine(), on_event=events.append, clock=lambda: now[0],
                          default_input=lambda: 1)
    await dog.recover("silence")
    dog.observe(np.zeros(512, dtype=np.float32))
    assert [e.action for e in events] == ["reopened"]
    dog.observe(np.full(512, 0.01, dtype=np.float32))
    dog.observe(np.full(512, 0.01, dtype=np.float32))
    assert [e.action for e in events] == ["reopened", "restored"]


# ── the audio engine and its adapter ─────────────────────────────────────────


class _Stream:
    def __init__(self, sd, kind) -> None:
        self.sd, self.kind = sd, kind

    def start(self):
        self.sd.open.append(self.kind)

    def _end(self):
        if self.kind in self.sd.open:
            self.sd.open.remove(self.kind)

    stop = abort = close = _end


class FakeSoundDevice:
    """sounddevice with the devices a test gives it. Nothing here reaches a real device."""

    PortAudioError = type("PortAudioError", (Exception,), {})

    def __init__(self) -> None:
        self.input = self.output = True
        self.open: list[str] = []
        self.refreshed = 0

    def InputStream(self, **kw):
        if not self.input:
            raise self.PortAudioError("Error querying device -1")
        return _Stream(self, "input")

    def OutputStream(self, **kw):
        if not self.output:
            raise self.PortAudioError("Error querying device -1")
        return _Stream(self, "output")

    def _terminate(self):
        self.refreshed += 1

    def _initialize(self):
        pass


@pytest.fixture
def sound(monkeypatch):
    sd = FakeSoundDevice()
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    return sd


async def test_the_engine_starts_once_a_microphone_is_there(sound):
    sound.input = False
    engine = ae.AudioEngine(echo_cancellation=False)
    port = PortAudioIn(engine)
    with pytest.raises(DeviceUnavailable) as caught:
        await port.start()
    assert caught.value.problem == NO_MICROPHONE and not engine.started and sound.open == []
    sound.input = True
    await port.start()
    try:
        assert engine.started and sound.refreshed == 1 and sorted(sound.open) == ["input", "output"]
        await port.stop()                                  # not owned: the app stops it
        assert engine.started
    finally:
        await engine.stop()
    assert sound.open == []


async def test_no_speaker_leaves_no_microphone_open(sound):
    sound.output = False
    engine = ae.AudioEngine(echo_cancellation=False)
    with pytest.raises(DeviceUnavailable) as caught:
        await PortAudioIn(engine).start()
    assert caught.value.problem == NO_SPEAKER and sound.open == []


async def test_an_owned_engine_closes_the_microphone_with_the_port(sound):
    engine = ae.AudioEngine(echo_cancellation=False)
    port = PortAudioIn(engine, owned=True)
    await port.start()
    await engine.play(np.zeros(24, dtype=np.float32))
    await port.stop()
    assert sound.open == [] and not engine.started and not engine.is_playing


async def test_the_direct_stream_names_the_missing_microphone(sound):
    sound.input = False
    with pytest.raises(DeviceUnavailable):
        await PortAudioIn(None).start()


# ── the log ──────────────────────────────────────────────────────────────────


def test_a_failure_reaches_the_log_with_its_place_and_without_its_message(caplog):
    from app.local.engine import _AppHandler, _install_app_local_handler

    def fails():
        try:
            raise ValueError("the words a person said")
        except ValueError as exc:
            raise RuntimeError("the words again") from exc

    logger = logging.getLogger("app.local")
    before, level = list(logger.handlers), logger.level
    for h in before:
        logger.removeHandler(h)
    try:
        _install_app_local_handler("info")
        (handler,) = [h for h in logger.handlers if isinstance(h, _AppHandler)]
        try:
            fails()
        except RuntimeError:
            record = logger.makeRecord("app.local.wake", logging.ERROR, __file__, 1,
                                       "voice host: crashed", (), sys.exc_info())
        text = handler.format(record)
    finally:
        logger.handlers[:] = before
        logger.setLevel(level)
    assert "test_missing_microphone.py" in text and "in fails" in text
    assert text.index("ValueError") < text.index("RuntimeError")
    assert "the words" not in text


def test_trace_lines_ends_on_a_loop_of_causes():
    a, b = ValueError(), KeyError()
    a.__cause__, b.__cause__ = b, a
    assert trace_lines(a).count("message not logged") == 2


def test_the_wake_route_reports_the_problem():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.local.routers.wake import router

    host, _ = _host(FakeAudioIn(), [])
    host.set_state(WakeState.ARMED)
    host._set_problem(NO_MICROPHONE)
    app = FastAPI()
    app.include_router(router)
    app.state.voice_host = host
    app.state.audio_engine = SimpleNamespace(started=False)
    body = TestClient(app).get("/v1/wake/state").json()
    assert body["state"] == "error" and body["problem"] == NO_MICROPHONE
