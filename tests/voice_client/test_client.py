"""What the client says about itself, and what the app may ask of it."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
from dataclasses import dataclass

import pytest

from app.local.voice import host as base
from app.local.voice.capture_watchdog import CaptureHealth
from app.local.voice.host import NO_MICROPHONE, DeviceUnavailable, VoiceConfig
from app.local.voice_client.client import CommandRefused, VoiceClient
from app.local.voice_client.link import EngineLink
from app.local.voice_client.main import EXIT_ALREADY_RUNNING, EXIT_SETTINGS, only_one
from app.local.voice_client.ports import (
    EngineDelegate,
    EngineGate,
    SessionLedger,
    VoiceUnavailable,
    Volume,
)
from tests.voice.unit.fakes import FakeRecognizer, FakeTalker, fake_ports

from .fake_engine import TOKEN, FakeEngine, says
from .test_client_host import Mic, _until


class Talker(FakeTalker):
    @dataclass
    class status:
        reason = "the weights do not match"

    def __init__(self, loads: bool = True) -> None:
        super().__init__()
        self.loads = loads

    async def wait_ready(self) -> bool:
        return self.loads


class App:
    """The app's end: the messages it got, and the client behind them."""

    def __init__(self, engine, *, mic=None, talker=None, build=None, heard=()) -> None:
        self.sent: list[dict] = []
        self.link = EngineLink(engine.address)
        self.mic = mic or Mic()

        def ports():
            delegate = EngineDelegate(self.link)
            return fake_ports(audio_in=self.mic, talker=Volume(talker or Talker()), delegate=delegate,
                              gate=EngineGate(delegate), store=SessionLedger(),
                              recognizer=FakeRecognizer(heard))

        self.client = VoiceClient(self.link, self.sent.append, config=VoiceConfig(keep_warm_s=0),
                                  build=build or ports)

    async def __aenter__(self):
        await self.link.check()
        await self.client.start()
        return self

    async def __aexit__(self, *exc):
        await self.client.stop()

    @property
    def statuses(self) -> list[str]:
        said = [m["status"] for m in self.sent if m["event"] == "state"]
        return [s for i, s in enumerate(said) if i == 0 or said[i - 1] != s]


async def test_it_starts_off_and_listens_when_it_is_asked():
    async with FakeEngine() as engine, App(engine) as app:
        assert app.statuses == ["starting", "off"] and not app.mic.is_open
        assert (await app.client.command("state", {}))["bound_to_caller"] is False
        assert await app.client.command("arm", {}) == {"state": "armed", "changed": True}
        assert app.mic.is_open and app.statuses[-1] == "ready"
        state = await app.client.command("state", {})
        assert state["state"] == "armed" and state["problem"] is None and state["bound_to_caller"]
        assert await app.client.command("disarm", {}) == {"state": "off", "changed": True}
        assert app.statuses[-1] == "off"


async def test_an_arm_that_comes_while_it_loads_is_kept():
    async with FakeEngine() as engine:
        app = App(engine)
        assert (await app.client.command("arm", {}))["state"] == "off"
        assert app.client.wake_state()["problem"] == "starting"
        async with app:
            assert await _until(lambda: app.client.status == "ready")


async def test_no_microphone_is_never_shown_as_listening(monkeypatch):
    monkeypatch.setattr(base, "DEVICE_RETRY_S", 0.02)

    class NoMic(Mic):
        missing = True

        async def start(self):
            if self.missing:
                raise DeviceUnavailable(NO_MICROPHONE)
            await super().start()

    async with FakeEngine() as engine, App(engine, mic=NoMic()) as app:
        assert (await app.client.command("arm", {}))["state"] == "error"
        assert app.statuses == ["starting", "off", "no_microphone"]
        assert app.client.wake_state()["problem"] == "no_microphone"
        with pytest.raises(CommandRefused) as caught:
            await app.client.command("start", {})
        assert caught.value.code == "no_microphone"
        app.mic.missing = False
        assert await _until(lambda: app.client.status == "ready")
        assert "ready" not in app.statuses[:-1] and "listening" not in app.statuses


async def test_a_microphone_that_goes_silent_is_named():
    async with FakeEngine() as engine, App(engine) as app:
        await app.client.command("arm", {})
        app.client.host.on_capture_health(CaptureHealth("silence", "reopened"))
        assert app.client.status == "no_sound" and app.client.wake_state()["state"] == "error"
        app.client.host.on_capture_health(CaptureHealth("silence", "restored"))
        assert app.client.status == "ready"


async def test_the_engine_coming_and_going_is_shown():
    async with FakeEngine() as engine, App(engine) as app:
        await app.client.command("arm", {})
        await engine.down()
        await app.link.check()
        assert app.client.status == "engine_unreachable"
        assert app.client.wake_state()["state"] == "armed"       # it does hear the person
        await engine.up()
        engine.token = "another"
        await app.link.check()
        assert app.client.status == "engine_refused"
        engine.token = TOKEN
        await app.link.check()
        assert app.client.status == "ready"


@pytest.mark.parametrize("how", ["cannot", "does not load"])
async def test_without_the_voice_nothing_listens_and_no_other_voice_is_used(how):
    def cannot():
        raise VoiceUnavailable("the weights are missing")

    async with FakeEngine() as engine:
        app = App(engine, build=cannot) if how == "cannot" else App(engine, talker=Talker(False))
        async with app:
            assert app.statuses == ["starting", "no_voice"]
            answer = await app.client.command("arm", {})
            assert answer["state"] == "error" and not app.mic.is_open
            with pytest.raises(CommandRefused) as caught:
                await app.client.command("start", {})
            assert caught.value.code == "no_voice"


async def test_a_conversation_reaches_the_app():
    async with FakeEngine([0.3, *says("Hello to you.", end=True)]) as engine:
        async with App(engine, heard=["hello there"]) as app:
            answer = await app.client.command("start", {})
            assert answer["state"] == "listening" and app.statuses[-1] == "listening"
            assert await _until(lambda: app.client.status == "off")
        replies = [m["data"] for m in app.sent if m["event"] == "wake.reply"]
        assert replies[-1]["text"] == "Hello to you." and replies[-1]["userText"] == "hello there"
        assert any(m["event"] == "wake.transcript" for m in app.sent)


async def test_a_timer_that_comes_due_is_said_here_while_it_listens():
    async with FakeEngine() as engine:
        talker = Talker()
        async with App(engine, talker=talker) as app:
            engine.due = {"r1": "Your timer is done.", "r2": "Time to stretch."}
            engine.happened = [{"event": "reminder.line",
                                "data": {"reminderId": "r1", "sessionId": "s"}}]
            await asyncio.sleep(0.3)
            assert talker.synthesized == [] and "r1" in engine.due   # off: it stays the engine's
            await app.client.command("arm", {})
            engine.happened.append({"event": "reminder.due", "data": {"id": "r2"}})
            engine.happened.append({"event": "reminder.line",
                                    "data": {"reminderId": "r2", "sessionId": "s"}})
            assert await _until(lambda: talker.synthesized)
            assert talker.synthesized == ["Time to stretch."] and engine.due == {
                "r1": "Your timer is done."}
            assert await _until(lambda: engine.receipts)            # told only once it was played to its end
            assert engine.receipts == [("n-r2", {"channel": "voice", "state": "said"})]


async def test_a_line_that_is_cut_short_is_reported_as_not_said():
    async with FakeEngine() as engine, App(engine, talker=Talker()) as app:
        app.client.host.ports.audio_out.play_clause = _stopped
        engine.due = {"r2": "Time to stretch."}
        await app.client.command("arm", {})
        engine.happened = [{"event": "reminder.line", "data": {"reminderId": "r2", "sessionId": "s"}}]
        assert await _until(lambda: engine.receipts)
        assert engine.receipts == [("n-r2", {"channel": "voice", "state": "refused", "reason": "interrupted"})]


async def _stopped(clause, *, on_played=None):
    """Playback that somebody stops: the end of it is never reported."""


async def test_a_receipt_waits_for_an_engine_that_is_away(monkeypatch):
    from app.local.voice_client import link as link_mod

    monkeypatch.setattr(link_mod, "REPORT_AGAIN_S", 0.02)
    async with FakeEngine() as engine:
        link = link_mod.EngineLink(engine.address)
        engine.receipt_status = 503
        report = asyncio.create_task(link.report("n1", "said"))
        await asyncio.sleep(0.1)
        await engine.down()
        await asyncio.sleep(0.1)
        assert not report.done()
        engine.receipt_status = 200
        await engine.up()
        assert await report is True and engine.receipts == [("n1", {"channel": "voice", "state": "said"})]
        await link.close()


async def test_what_came_due_before_is_reported_after_the_reply_that_carried_it():
    script = [*says("Fine.", "Earlier, your timer ended.", end=True)]
    script[-1]["data"]["told"] = ["n7"]
    async with FakeEngine(script) as engine, App(engine, heard=["how are you"]) as app:
        await app.client.command("start", {})
        assert await _until(lambda: engine.receipts)
        assert engine.receipts == [("n7", {"channel": "voice", "state": "said"})]


async def test_mute_and_end():
    async with FakeEngine(["hang"]) as engine, App(engine, heard=["hello there"]) as app:
        assert await app.client.command("mute", {"muted": True}) == {"muted": False, "state": "off"}
        await app.client.command("start", {})
        assert (await app.client.command("mute", {"muted": True}))["muted"] is True
        assert app.client.wake_state()["muted"] is True
        assert (await app.client.command("stop", {}))["stopped"] is True
        assert await _until(lambda: app.client.status == "off" and not app.mic.is_open)


async def test_an_unknown_command_is_refused():
    async with FakeEngine() as engine, App(engine) as app:
        for name, args in (("open_the_door", {}), ("power", {"event": "explode"})):
            with pytest.raises(CommandRefused):
                await app.client.command(name, args)


# ── the process ──────────────────────────────────────────────────────────────


def _run(env: dict, home, code: str | None = None, stdin: str = "", timeout: float = 60):
    """The client as its own process. `code` runs first and puts fakes in place of the models."""
    script = textwrap.dedent(code or "") + "\nfrom app.local.voice_client.main import run\nrun()\n"
    clean = {k: v for k, v in os.environ.items() if not k.startswith("VOXSCRIBE_")}
    return subprocess.run([sys.executable, "-c", script], input=stdin, capture_output=True,
                          text=True, timeout=timeout,
                          env={**clean, "HOME": str(home), **env})


FAKES = """
    import builtins
    from app.local.voice_client import ports
    from tests.voice_client.test_client import Mic, Talker
    from tests.voice.unit.fakes import fake_ports

    class Engine:
        capture_rate, capture_device, started = 16_000, 0, False
        def subscribe(self):
            import asyncio
            return asyncio.Queue()
        def unsubscribe(self, q):
            pass

    class ProcessMic(Mic):
        engine = Engine()

    def build(settings, link, alone=None):
        print("a library that prints", flush=True)
        delegate = ports.EngineDelegate(link)
        return fake_ports(audio_in=ProcessMic(), talker=ports.Volume(Talker()), delegate=delegate,
                          gate=ports.EngineGate(delegate), store=ports.SessionLedger())

    ports.build_ports = build
"""


def test_a_wrong_address_ends_the_process_and_repeats_nothing(tmp_path):
    out = _run({"VOXSCRIBE_ENGINE_URL": "http://engine.example.test",
                "VOXSCRIBE_ENGINE_TOKEN": TOKEN}, tmp_path)
    assert out.returncode == EXIT_SETTINGS
    assert json.loads(out.stdout) == {"event": "exit", "reason": "settings"}
    assert "https" in out.stderr
    assert TOKEN not in out.stderr and "engine.example.test" not in out.stderr


def test_a_second_client_does_not_start(tmp_path):
    held = only_one(tmp_path / ".voxscribe" / "voice-client.lock")
    try:
        out = _run({"VOXSCRIBE_ENGINE_URL": "http://127.0.0.1:9", "VOXSCRIBE_ENGINE_TOKEN": TOKEN},
                   tmp_path)
    finally:
        held.close()
    assert out.returncode == EXIT_ALREADY_RUNNING
    assert json.loads(out.stdout)["reason"] == "already_running"


def test_the_app_leaving_stops_the_process(tmp_path):
    """No engine answers here, on purpose: the client starts all the same and says so."""
    lines = "\n".join(['{"id": 1, "cmd": "arm"}', "not json", '{"id": 2, "cmd": "nonsense"}', ""])
    script = FAKES + """
    import asyncio
    from app.local.voice_client import main
    real = main.read_lines
    def read_lines(fd, on_line, on_end):        # leave a second between the commands and the end
        import threading
        return real(fd, on_line, lambda: threading.Timer(1.5, on_end).start())
    main.read_lines = read_lines
    """
    out = _run({"VOXSCRIBE_ENGINE_URL": "http://127.0.0.1:9", "VOXSCRIBE_ENGINE_TOKEN": TOKEN},
               tmp_path, script, stdin=lines)
    assert out.returncode == 0, out.stderr
    said = [json.loads(line) for line in out.stdout.splitlines()]     # nothing but the protocol
    answers = {m["id"]: m for m in said if m["event"] == "answer"}
    assert answers[2]["error"] == "unknown_command" and "result" in answers[1]
    states = [m["status"] for m in said if m["event"] == "state"]
    assert states[0] == "starting" and states[-1] in ("engine_unreachable", "off")
    assert "engine_unreachable" in states
    assert "a library that prints" in out.stderr
    assert TOKEN not in out.stderr + out.stdout and "127.0.0.1" not in out.stderr + out.stdout


def test_the_persons_own_assistant_has_no_limit_of_turns_and_senior_care_keeps_its_own(monkeypatch):
    from importlib.resources import files

    from app.local.voice_client import main

    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1/none")     # only read, never opened
    care = files("voxscribe.profile") / "profiles" / "senior_care.yaml"
    assert main.voice_settings({})[1].max_turns == 0
    assert main.voice_settings({"VOXSCRIBE_PROFILE": str(care)})[1].max_turns == 50
