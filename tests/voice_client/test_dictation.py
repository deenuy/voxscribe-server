"""What is dictated stays in this program: no sound and no word goes to the engine, a file or a log. And at every way out the
microphone is closed, or left to the wake phrase when that is on."""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import numpy as np
import pytest

from app.local.voice.held import AFTER_S, LONGEST_S, Held
from app.local.voice_client import dictation
from app.local.voice_client.client import CommandRefused
from app.local.voice_client.ports import EngineDelegate, EngineGate, SessionLedger, Volume
from tests.voice.unit.fakes import FakeRecognizer, fake_ports

from .fake_engine import FakeEngine
from .test_client import App, Talker
from .test_client_host import Mic, _until

WORDS = "Zebulon paid the plumber in marigolds"


class Stream:
    """Hears the same words in whatever is loud. Quiet sound is a pause."""

    def __init__(self) -> None:
        self.heard_ms, self.speaking, self._new = 0, False, False

    def push(self, sound):
        self.heard_ms += len(sound) * 1000 // 16_000
        self.speaking = bool(np.abs(sound).max(initial=0) > 0.01)
        self._new = self.speaking
        return []

    def pop_partials(self):
        return [SimpleNamespace(text=WORDS)] if self._new else []

    def flush(self):
        return []


class Recognizer(FakeRecognizer):
    def open_stream(self, session_id):
        return Stream()


class Sound(Mic):
    """A microphone whose sound the test gives."""

    def __init__(self) -> None:
        super().__init__()
        self.queues = []

    def subscribe(self):
        self.queues.append(asyncio.Queue())
        return self.queues[-1]

    def give(self, seconds: float, loud: bool = True) -> None:
        for _ in range(int(seconds * 10)):
            for q in self.queues:
                q.put_nowait(np.full(1600, 0.2 if loud else 0.0, dtype=np.float32))


def client_app(engine, mic) -> App:
    app = App(engine, mic=mic)

    def ports():
        delegate = EngineDelegate(app.link)
        return fake_ports(audio_in=mic, talker=Volume(Talker()), delegate=delegate, gate=EngineGate(delegate), store=SessionLedger(), recognizer=Recognizer())
    app.client._build = ports
    return app


def said(app, key: str) -> list:
    return [m["data"][key] for m in app.sent if m["event"] == "dictation" and key in m["data"]]


async def begin(app, mic) -> None:
    await app.client.command("dictate_start", {"ref": "a"})
    assert mic.is_open and said(app, "phase")[-1] == "listening"
    mic.give(1)
    assert await _until(lambda: said(app, "words"))


async def stop(app, _mic):
    await app.client.command("dictate_stop", {})


async def cancel(app, _mic):
    await app.client.command("dictate_cancel", {})


async def silence(_app, mic):
    mic.give(3, loud=False)


async def a_minute(_app, mic):
    mic.give(61)


async def a_locked_screen(app, _mic):
    await app.client.command("power", {"event": "lock"})


async def a_conversation(app, _mic):
    await app.client._dictation.end(dictation.CONVERSATION)


async def no_more_sound(_app, _mic):
    pass


@pytest.mark.parametrize("way, reason, kept", [
    (stop, "stopped", True), (silence, "silence", True), (a_minute, "time", True), (no_more_sound, "no_microphone", True),
    (cancel, "cancelled", False), (a_locked_screen, "cancelled", False), (a_conversation, "conversation", False)])
async def test_the_microphone_is_closed_at_every_way_out(monkeypatch, way, reason, kept):
    monkeypatch.setattr(dictation, "NO_SOUND_S", 0.5)
    async with FakeEngine() as engine:
        mic = Sound()
        async with client_app(engine, mic) as app:
            await begin(app, mic)
            await way(app, mic)
            assert await _until(lambda: said(app, "phase")[-1] == "off")
            assert not mic.is_open and mic.queues == []
            assert said(app, "reason") == [reason] and said(app, "text") == [WORDS if kept else None]


async def test_it_ends_with_the_client():
    async with FakeEngine() as engine:
        mic = Sound()
        app = client_app(engine, mic)
        async with app:
            await begin(app, mic)
        assert not mic.is_open


async def test_a_cancel_right_behind_the_start_closes_it():
    async with FakeEngine() as engine:
        mic = Sound()
        async with client_app(engine, mic) as app:
            await app.client.command("dictate_start", {"ref": "a"})
            await app.client.command("dictate_cancel", {})
            assert not mic.is_open and said(app, "phase")[-1] == "off"


async def test_with_the_wake_phrase_on_the_microphone_stays_and_hears_no_wake_phrase():
    async with FakeEngine() as engine:
        mic = Sound()
        async with client_app(engine, mic) as app:
            await app.client.command("arm", {})
            assert await _until(lambda: app.client.status == "ready")
            await begin(app, mic)
            assert app.client.host.held.active
            await app.client.command("dictate_stop", {})
            assert await _until(lambda: said(app, "phase")[-1] == "off")
            assert mic.is_open and app.client.status == "ready"
            assert await _until(lambda: not app.client.host.held.active)


async def test_it_is_refused_while_a_conversation_is_open():
    async with FakeEngine() as engine:
        mic = Sound()
        async with client_app(engine, mic) as app:
            app.client.host._claimed = True
            with pytest.raises(CommandRefused) as refused:
                await app.client.command("dictate_start", {"ref": "a"})
            app.client.host._claimed = False
            assert refused.value.code == "conversation_open" and not mic.is_open


async def test_no_sound_and_no_word_leaves_this_program(caplog, tmp_path, monkeypatch):
    caplog.set_level(logging.DEBUG)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    async with FakeEngine() as engine:
        mic = Sound()
        async with client_app(engine, mic) as app:
            await begin(app, mic)
            await app.client.command("dictate_stop", {})
            assert await _until(lambda: said(app, "phase")[-1] == "off")
            assert said(app, "text") == [WORDS]                     # the app has them
            assert engine.asked == [] and engine.receipts == []     # and the engine was asked for nothing
    assert "Zebulon" not in caplog.text and "marigolds" not in caplog.text
    assert list(tmp_path.rglob("*")) == []


def test_the_wake_phrase_comes_back_by_itself():
    class Gate:
        resets = 0

        def reset(self):
            self.resets += 1
    at, gate = [0.0], Gate()
    held = Held(lambda: at[0])
    assert not held.over(gate)
    held.hold(10_000)                                               # nobody comes back to end it
    assert held.over(gate) and held.over(gate) and gate.resets == 1
    at[0] = LONGEST_S + 1
    assert not held.over(gate)
    held.hold(60)
    held.hold(0)
    at[0] += AFTER_S + 0.1
    assert not held.over(gate)
