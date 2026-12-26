"""The assistant is ready before the wake phrase and says when it has stopped (PL72, X36).

Found in the room on 2026-12-26: the recognizer for a session's words was loaded after the first
wake phrase; nothing kept the models loaded while the device waited, so a first request after a
few idle minutes ran into time limits; capture was muted for two seconds after each cue, most of
it silent padding in the cue's file; a thinking line played in front of a reply whose words were
ready; and a session that ended on its own made no sound.
"""
from __future__ import annotations

import asyncio
import struct
import time
import types

import numpy as np
import pytest

from app.local.config import Config
from app.local.voice.adapters import audio_portaudio
from app.local.voice.adapters.asr_whisper import WhisperRecognizer
from app.local.voice.adapters.audio_portaudio import (
    CHIME_DECAY_MS,
    PortAudioOut,
    cue_audible_ms,
    cue_duration_ms,
)
from app.local.voice.expression import NATURAL
from app.local.voice.host import (
    CHIME_CLOSED,
    SessionBinding,
    StreamClock,
    VoiceConfig,
    VoiceHost,
    WakeState,
)
from tests.voice.unit.fakes import (
    EndlessQueue,
    FakeAudioOut,
    FakeDelegate,
    FakeRecognizer,
    FakeTalker,
    fake_ports,
)
from tests.voice.unit.test_thinking_lines import Late, LineTalker, Speaker, _kinds

# ── the recognizer is loaded before the first wake ───────────────────────────


class _Confirm:
    def __init__(self) -> None:
        self.warmed = 0
        self.decodes = 0

    def warm(self) -> None:
        self.warmed += 1

    def __call__(self, window, prompt=None):
        self.decodes += 1
        return []


class _SessionAsr:
    def __init__(self, fail: bool = False) -> None:
        self.touched = 0
        self.fail = fail

    def touch(self) -> None:
        if self.fail:
            raise RuntimeError("no model")
        self.touched += 1


def test_x36_warming_the_recognizer_loads_the_session_model_too():
    confirm, asr = _Confirm(), _SessionAsr()
    WhisperRecognizer(asr, None, confirm=confirm).warm()
    assert confirm.warmed == 1 and asr.touched == 1


def test_x36_a_touch_runs_both_models_and_never_raises():
    confirm, asr = _Confirm(), _SessionAsr(fail=True)
    recognizer = WhisperRecognizer(asr, None, confirm=confirm)
    recognizer.touch()                              # the failure is logged, not raised
    assert confirm.decodes == 1
    WhisperRecognizer(None, None, confirm=confirm).touch()      # no session recognizer at all


# ── the models are kept loaded while the device waits ────────────────────────


class _Counting(FakeDelegate):
    def __init__(self) -> None:
        super().__init__()
        self.warms = 0

    async def warm(self) -> None:
        self.warms += 1


class _TouchRecognizer(FakeRecognizer):
    def __init__(self) -> None:
        super().__init__()
        self.touches = 0

    def touch(self) -> None:
        self.touches += 1


class _TouchTalker(FakeTalker):
    def __init__(self) -> None:
        super().__init__()
        self.touches = 0

    async def touch(self) -> None:
        self.touches += 1


def _waiting_host(**config):
    ports = fake_ports(delegate=_Counting(), recognizer=_TouchRecognizer(), talker=_TouchTalker())
    return VoiceHost(VoiceConfig(**config), ports=ports), ports


async def test_x36_each_model_is_touched_while_armed():
    host, ports = _waiting_host(keep_warm_s=0.01)
    host.set_state(WakeState.ARMED)
    task = asyncio.create_task(host._stay_warm(ports))
    await asyncio.sleep(0.08)
    task.cancel()
    assert ports.delegate.warms >= 2 and ports.recognizer.touches >= 2
    assert ports.talker.touches >= 2


async def test_x36_nothing_is_touched_during_a_session_or_when_turned_off():
    host, ports = _waiting_host(keep_warm_s=0.01)
    host.set_state(WakeState.LISTENING)             # a session keeps its own models busy
    task = asyncio.create_task(host._stay_warm(ports))
    await asyncio.sleep(0.05)
    task.cancel()
    assert ports.delegate.warms == 0 and ports.recognizer.touches == 0

    host, ports = _waiting_host(keep_warm_s=0)
    host.set_state(WakeState.ARMED)
    await asyncio.wait_for(host._stay_warm(ports), timeout=1)    # off: returns at once
    assert ports.delegate.warms == 0


async def test_x36_a_model_that_cannot_be_touched_does_not_stop_the_others():
    host, ports = _waiting_host()

    async def broken() -> None:
        raise RuntimeError("the reply model is not running")

    ports.delegate.warm = broken
    await host._touch_models(ports)
    assert ports.recognizer.touches == 1 and ports.talker.touches == 1
    await host._touch_models(ports, recognizer=False)       # at the wake phrase
    assert ports.recognizer.touches == 1 and ports.talker.touches == 2


def test_x36_the_keep_warm_interval_is_configured(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert Config().voice_keep_warm_s == 60.0
    monkeypatch.setenv("VOXSCRIBE_VOICE_KEEP_WARM_S", "0")
    assert Config.from_env().voice_keep_warm_s == 0
    assert VoiceConfig.from_settings(Config.from_env()).keep_warm_s == 0
    monkeypatch.setenv("VOXSCRIBE_VOICE_KEEP_WARM_S", "5")
    with pytest.raises(SystemExit):
        Config.from_env()


# ── capture is muted only while a cue can be heard ───────────────────────────


def _padded_aiff(path, audible_s: float, total_s: float, *, rate: int = 48000, bits: int = 24,
                 channels: int = 2) -> None:
    """An AIFF like the system cues: a tone for `audible_s`, then silence up to `total_s`."""
    frames = int(total_s * rate)
    width = bits // 8
    tone = (np.sin(np.arange(int(audible_s * rate)) * 0.2) * (2 ** (bits - 1) - 1) * 0.8)
    samples = np.zeros(frames, dtype=np.int64)
    samples[:len(tone)] = tone.astype(np.int64)
    one = b"".join(int(v).to_bytes(width, "big", signed=True) * channels for v in samples)
    exponent, mantissa = 16383 + rate.bit_length() - 1, rate << (64 - rate.bit_length())
    comm = struct.pack(">hIh", channels, frames, bits) + struct.pack(">H", exponent) + \
        mantissa.to_bytes(8, "big")
    ssnd = struct.pack(">II", 0, 0) + one
    body = b"AIFF" + b"COMM" + struct.pack(">I", len(comm)) + comm + \
        b"SSND" + struct.pack(">I", len(ssnd)) + ssnd
    path.write_bytes(b"FORM" + struct.pack(">I", len(body)) + body)


def test_x36_a_cue_is_as_long_as_it_can_be_heard(tmp_path):
    cue_audible_ms.cache_clear()
    cue_duration_ms.cache_clear()
    cue = tmp_path / "padded.aiff"
    _padded_aiff(cue, audible_s=0.6, total_s=1.65)
    assert cue_duration_ms(str(cue)) == 1650
    assert 590 <= cue_audible_ms(str(cue)) <= 610
    sixteen = tmp_path / "sixteen.aiff"
    _padded_aiff(sixteen, audible_s=0.2, total_s=1.0, rate=44100, bits=16, channels=1)
    assert 190 <= cue_audible_ms(str(sixteen)) <= 210


def test_x36_a_cue_that_cannot_be_read_counts_as_its_whole_length(tmp_path):
    cue_audible_ms.cache_clear()
    cue_duration_ms.cache_clear()
    (tmp_path / "bad.aiff").write_bytes(b"not a sound")
    assert cue_audible_ms(str(tmp_path / "bad.aiff")) == audio_portaudio.CHIME_DURATION_MS
    silent = tmp_path / "silent.aiff"
    _padded_aiff(silent, audible_s=0.0, total_s=0.5)
    assert cue_audible_ms(str(silent)) == 500           # nothing to measure: the whole file


async def test_x36_capture_is_muted_while_the_cue_can_be_heard_and_for_its_decay(tmp_path,
                                                                                monkeypatch):
    cue_audible_ms.cache_clear()
    cue_duration_ms.cache_clear()
    cue = tmp_path / "ack.aiff"
    _padded_aiff(cue, audible_s=0.6, total_s=1.65)
    muted: list[int] = []
    engine = types.SimpleNamespace(echo_guard=types.SimpleNamespace(notify_chime=muted.append))
    monkeypatch.setattr(audio_portaudio.subprocess, "run", lambda *a, **k: None)
    await PortAudioOut(engine).play_file(str(cue))
    assert muted == [cue_audible_ms(str(cue)) + CHIME_DECAY_MS]
    assert muted[0] < 1000                       # it was 1950: the person was not heard


# ── a thinking line never plays in front of words that are ready ─────────────


class SlowVoice(LineTalker):
    """A voice whose first clause takes `synth_s` to make: the reply has its words, not its
    sound, when the thinking line comes due."""

    def __init__(self, synth_s: float) -> None:
        super().__init__()
        self.synth_s = synth_s

    async def synthesize(self, text: str) -> np.ndarray:
        await asyncio.sleep(self.synth_s)
        return await super().synthesize(text)


def _host(delegate, talker):
    ports = fake_ports(delegate=delegate, talker=talker, audio_out=Speaker(),
                       clock=StreamClock(mono=lambda: int(time.monotonic() * 1000)))
    return VoiceHost(VoiceConfig(expressiveness=NATURAL, thinking_after_s=0.05), ports=ports), ports


async def _turn(host, ports, text):
    with host._scope.session(SessionBinding()) as session:
        session.expressiveness = NATURAL
        return await host._reply("s1", 1, text, turn_end_ms=ports.clock.mono_ms(), audio_q=None)


async def test_x36_no_thinking_line_once_the_reply_has_its_words():
    host, ports = _host(Late(0.0), SlowVoice(0.25))      # words at once, sound 250 ms later
    result = await _turn(host, ports, "what is two plus two")
    assert ports.talker.lines == [] and _kinds(ports.audio_out) == ["reply"]
    assert result.text == "The answer is four."


async def test_x36_a_reply_with_no_words_yet_still_gets_its_line():
    host, ports = _host(Late(0.25), SlowVoice(0.0))      # the model itself is late
    await _turn(host, ports, "what is two plus two")
    assert len(ports.talker.lines) == 1 and _kinds(ports.audio_out) == ["line", "reply"]


# ── a session that ends on its own says so ───────────────────────────────────


async def test_x36_a_session_that_times_out_plays_the_closing_cue():
    out = FakeAudioOut()
    ports = fake_ports(audio_out=out, recognizer=FakeRecognizer(turns=["what time is it"]))
    await asyncio.wait_for(VoiceHost(VoiceConfig(), ports=ports).run_session(
        EndlessQueue(), score=1.0), timeout=30)
    assert out.files[-1] == CHIME_CLOSED and out.files.count(CHIME_CLOSED) == 1


async def test_x36_a_session_in_which_nothing_was_said_plays_it_too():
    out = FakeAudioOut()
    ports = fake_ports(audio_out=out, recognizer=FakeRecognizer(turns=[]))
    await asyncio.wait_for(VoiceHost(VoiceConfig(), ports=ports).run_session(
        EndlessQueue(), score=1.0), timeout=30)
    assert out.files.count(CHIME_CLOSED) == 1


def test_x38_a_touch_at_the_wake_phrase_is_skipped_when_the_models_were_just_touched():
    import time

    from app.local.voice.host import VoiceConfig, VoiceHost

    host = VoiceHost(VoiceConfig(keep_warm_s=60.0), ports=fake_ports())
    assert host._touch_is_stale()                   # never touched
    host._touched_at = time.monotonic()
    assert not host._touch_is_stale()               # a moment ago: leave the recognizer alone
    host._touched_at = time.monotonic() - 61
    assert host._touch_is_stale()
    off = VoiceHost(VoiceConfig(keep_warm_s=0.0), ports=fake_ports())
    off._touched_at = time.monotonic()
    assert off._touch_is_stale()                    # keeping warm is off: touch at every wake
