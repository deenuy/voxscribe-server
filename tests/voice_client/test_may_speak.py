"""May Vox speak by itself now (VOX-JDG-003)? What the Mac says is the test's: nothing here asks this machine."""
from __future__ import annotations

import logging

import pytest

from app.local.voice.capture_watchdog import CaptureHealth
from app.local.voice_client import around as mac
from tests.voice_client.fake_engine import FakeEngine
from tests.voice_client.test_client import App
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
