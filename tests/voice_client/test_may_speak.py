"""May Vox speak by itself now (VOX-JDG-003)? What the Mac says is the test's: nothing here asks this machine."""
from __future__ import annotations

import asyncio
import logging

import pytest

from app.local.voice import host as base
from app.local.voice.capture_watchdog import CaptureHealth
from app.local.voice_client import around as mac
from tests.voice_client.fake_engine import FakeEngine
from tests.voice_client.test_client import App, Talker, _stopped
from tests.voice_client.test_client_host import _until


class Room:
    """Somebody at an unlocked Mac, and nobody else at the microphone."""

    def __init__(self, *, locked=False, idle=10.0, elsewhere=False) -> None:
        self.answers = {"locked": locked, "idle": idle, "elsewhere": elsewhere}

    def _say(self, what):
        if isinstance(self.answers[what], Exception):
            raise self.answers[what]
        return self.answers[what]

    def locked(self):
        return self._say("locked")

    def idle_s(self):
        return self._say("idle")

    def microphone_elsewhere(self):
        return self._say("elsewhere")


@pytest.mark.parametrize("answers, reason", [
    ({}, None), ({"locked": True}, "locked"), ({"locked": None}, "lock_unknown"), ({"idle": 301.0}, "away"), ({"idle": 299.0}, None),
    ({"idle": None}, "away_unknown"), ({"elsewhere": True}, "microphone_in_use"), ({"elsewhere": None}, "microphone_unknown"),
    ({"elsewhere": OSError("a program's name")}, "microphone_unknown"), ({"locked": True, "elsewhere": True}, "locked"),
])
def test_what_is_false_or_unknown_means_silence(answers, reason, caplog):
    assert mac.why_not(Room(**answers)) == reason
    assert "a program's name" not in caplog.text


def test_a_machine_that_cannot_say_stays_silent():
    assert mac.why_not(mac.Unknown()) == "lock_unknown"


async def may(app) -> dict:
    return await app.client.command("may_speak", {})


async def test_the_client_says_yes_or_no_with_a_code(caplog):
    async with FakeEngine(["hang"]) as engine, App(engine, heard=["hello there"]) as app:
        app.client._around = room = Room()
        assert await may(app) == {"may": False, "reason": "off"}
        await app.client.command("arm", {})
        assert await may(app) == {"may": True, "reason": None}
        room.answers["locked"] = True
        assert (await may(app))["reason"] == "locked"
        room.answers["locked"] = False
        await app.client.command("power", {"event": "sleep"})
        assert (await may(app))["reason"] == "asleep"
        await app.client.command("power", {"event": "wake"})
        assert (await may(app))["may"] is True
        app.client.host.on_capture_health(CaptureHealth("stall", "reopen_failed"))
        assert (await may(app))["reason"] == "no_microphone"
        app.client.host.on_capture_health(CaptureHealth("stall", "restored"))
        await app.client.command("start", {})
        assert (await may(app))["reason"] == "in_conversation"
        await app.client.command("mute", {"muted": True})
        assert (await may(app))["reason"] == "muted"


async def test_it_does_not_speak_when_the_engine_is_not_there():
    async with FakeEngine() as engine, App(engine) as app:
        app.client._around = Room()
        await app.client.command("arm", {})
        await engine.down()
        await app.link.check()
        assert await _until(lambda: app.client.status == "engine_unreachable")
        assert (await may(app))["reason"] == "not_ready"


async def test_a_log_holds_the_code_at_most(caplog):
    with caplog.at_level(logging.DEBUG):
        mac.why_not(Room(elsewhere=RuntimeError("Private Program")))
    assert "Private Program" not in caplog.text


# ── a line about the calendar ────────────────────────────────────────────────

LINE = "Robin, you have an interview in one hour. Are you prepared?"


class Hears(App):
    def __init__(self, engine, **kw) -> None:
        self.talker = Talker()
        super().__init__(engine, talker=self.talker, **kw)
        self.client._around = self.room = Room()

    async def ask(self, engine, notice: str = "n1") -> None:
        engine.happened.append({"event": "notification.line", "data": {"notificationId": notice}})
        assert await _until(lambda: engine.receipts)


async def test_it_says_the_line_when_it_may_and_reports_its_end():
    async with FakeEngine() as engine, Hears(engine) as app:
        engine.notices = {"n1": LINE}
        await app.client.command("arm", {})
        await app.ask(engine)
        assert app.talker.synthesized == [LINE] and base.CHIME_DUE in app.client.host.ports.audio_out.files
        assert engine.receipts == [("n1", {"channel": "voice", "state": "said"})]


@pytest.mark.parametrize("change, reason", [("locked", "locked"), ("elsewhere", "microphone_in_use")])
async def test_it_fetches_no_line_when_it_may_not_and_says_why(change, reason):
    async with FakeEngine() as engine, Hears(engine) as app:
        engine.notices = {"n1": LINE}
        await app.client.command("arm", {})
        app.room.answers[change] = True
        await app.ask(engine)
        assert app.talker.synthesized == [] and "n1" in engine.notices
        assert engine.receipts == [("n1", {"channel": "voice", "state": "refused", "reason": reason})]


async def test_it_never_speaks_over_a_person():
    async with FakeEngine() as engine, Hears(engine) as app:
        engine.notices = {"n1": LINE}
        await app.client.command("arm", {})
        host = app.client.host
        host._last_voice_mono = host.ports.clock.mono_ms() / 1000 + 3600        # somebody goes on talking
        await app.ask(engine)
        assert app.talker.synthesized == []
        assert engine.receipts == [("n1", {"channel": "voice", "state": "refused", "reason": "person_speaking"})]


async def test_what_changes_while_it_waits_for_a_quiet_room_counts():
    async with FakeEngine() as engine, Hears(engine) as app:
        engine.notices = {"n1": LINE}
        await app.client.command("arm", {})
        quiet = app.client.host._quiet_room

        async def then_the_screen_is_locked(hold_s=None):
            app.room.answers["locked"] = True
            return await quiet(hold_s)

        app.client.host._quiet_room = then_the_screen_is_locked
        await app.ask(engine)
        assert app.talker.synthesized == [] and engine.receipts[0][1]["reason"] == "locked"


async def test_an_entry_that_is_gone_is_not_said_and_nothing_is_reported():
    async with FakeEngine() as engine, Hears(engine) as app:
        await app.client.command("arm", {})
        engine.happened.append({"event": "notification.line", "data": {"notificationId": "n1"}})
        await asyncio.sleep(0.4)
        assert app.talker.synthesized == [] and engine.receipts == []


async def test_a_line_without_an_end_is_not_called_said():
    async with FakeEngine() as engine, Hears(engine) as app:
        engine.notices = {"n1": LINE}
        app.client.host.ports.audio_out.play_clause = _stopped
        await app.client.command("arm", {})
        await app.ask(engine)
        assert engine.receipts == [("n1", {"channel": "voice", "state": "refused", "reason": "interrupted"})]
