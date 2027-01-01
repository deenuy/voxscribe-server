"""What this client tells of itself with the first turn of a conversation, for the record of it (app/local/record/client.py): the app, the code and the
model of each job. Never the name of the computer or of a sound device."""
from __future__ import annotations

from collections.abc import Mapping

from app.local.version import commit, engine_version

APP_ENV = "VOXSCRIBE_APP_VERSION"           # the app that started this process says its own version
RUN_ENV, TRAVEL_ENV = "VOXSCRIBE_TEST_RUN", "VOXSCRIBE_TEST_TRAVEL"     # set by a run of a test, and by nothing else


def of(env: Mapping[str, str], *, hears: str, speaks: str, wakes: str) -> dict:
    found = {"app": "VoxScribe" if env.get(APP_ENV) else "voice client", "version": env.get(APP_ENV) or engine_version(), "commit": commit(), "computer": "macbook",
             "models": {"speechToText": hears, "textToSpeech": speaks, "turnDetector": "silero", "wakeWord": wakes},
             "testRun": env.get(RUN_ENV), "travelMode": env.get(TRAVEL_ENV, "").lower() in ("1", "true", "on") if env.get(RUN_ENV) else None}
    return {k: v for k, v in found.items() if v is not None}
