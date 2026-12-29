"""Dictation keeps nothing: no sound, no words, no row, no line in a log. And Vox hears its name again afterwards, whatever happens."""
from __future__ import annotations

import asyncio
import json
import logging

import numpy as np

from app.local import dictation, events
from app.local.voice.held import AFTER_S, LONGEST_S, Held
from tests.ask.conftest import fetch
from tests.test_client_turns import engine

WORDS = "Zebulon paid the plumber in marigolds"


class Recognizer:
    """Hears the same words in every piece of sound that has speech."""

    loaded = True

    def transcribe(self, samples, sample_rate, session_id, initial_prompt=None):
        from voxscribe.models import TranscriptChunk
        return [TranscriptChunk(chunk_id="c", session_id=session_id, text=WORDS, t_start_ms=0, t_end_ms=500, confidence=0.9, gap_ms_before=0)]


def sound(seconds: float, loud: bool) -> list[bytes]:
    """Pieces of a tenth of a second."""
    rng = np.random.default_rng(1)
    one = (rng.standard_normal(1600) * (6000 if loud else 8)).clip(-32768, 32767).astype("<i2").tobytes()
    return [one] * int(seconds * 10)


async def dictated(app, pieces: list, path: str = "/v1/dictation") -> list[dict]:
    """What the socket answers, spoken to as the server does it."""
    inbox, outbox = asyncio.Queue(), []
    inbox.put_nowait({"type": "websocket.connect"})
    for piece in pieces:
        inbox.put_nowait({"type": "websocket.receive", **({"bytes": piece} if isinstance(piece, bytes) else {"text": json.dumps({"type": piece})})})
    if pieces and pieces[-1] == "gone":
        inbox._queue.pop()
        inbox.put_nowait({"type": "websocket.disconnect", "code": 1006})

    async def send(message):
        outbox.append(message)
    scope = {"type": "websocket", "path": path, "raw_path": path.encode(), "query_string": b"", "headers": [], "subprotocols": [], "scheme": "ws",
             "client": ("test", 1), "server": ("test", 80), "root_path": "", "app": app, "state": {}, "asgi": {"version": "3.0"}, "http_version": "1.1"}
    await asyncio.wait_for(app(scope, inbox.get, send), 30)
    return [json.loads(m["text"]) for m in outbox if m["type"] == "websocket.send" and m.get("text")]


async def everything(app) -> str:
    """Every row of every table, as text."""
    names = await fetch(app, "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'")
    rows = [await fetch(app, f'SELECT row_to_json(t)::text FROM "{name}" t') for (name,) in names]
    return " ".join(r for some in rows for (r,) in some)


async def test_sound_and_words_are_kept_nowhere(throwaway_schema, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    published = []
    monkeypatch.setattr(events, "publish", lambda *a, **_k: published.append(a))
    async with engine(throwaway_schema) as (app, _):
        app.state.providers["asr"] = Recognizer()
        meetings = await fetch(app, "SELECT count(*) FROM meetings")
        before = {p for p in app.state.data_dir.rglob("*") if p.is_file()}
        for pieces in ([*sound(1.5, True), "stop"], [*sound(1.5, True), "cancel"], [*sound(1.5, True), "gone"], [*sound(1.5, True), *sound(4, False)]):
            said = await dictated(app, pieces)
            if pieces[-1] not in ("cancel", "gone"):
                assert WORDS in said[-1]["text"] and said[-1]["reason"] in ("stopped", "silence")
            else:
                assert all(m["type"] != "done" for m in said)       # thrown away: the words are not given either
        await asyncio.sleep(0.3)                                    # what is written in the background
        assert await fetch(app, "SELECT count(*) FROM meetings") == meetings
        assert "Zebulon" not in await everything(app) and "marigolds" not in str(published)
        assert {p for p in app.state.data_dir.rglob("*") if p.is_file()} == before
        assert "Zebulon" not in caplog.text and "marigolds" not in caplog.text
        assert dictation.Dictations.of(app)._now == {}


def test_the_wake_phrase_comes_back_by_itself():
    class Gate:
        resets = 0

        def reset(self):
            self.resets += 1
    at, gate = [0.0], Gate()
    held = Held(lambda: at[0])
    assert not held.over(gate)
    held.hold(10_000)                                   # nobody comes back to end it
    assert held.over(gate) and held.over(gate) and gate.resets == 1
    at[0] = LONGEST_S + 1
    assert not held.over(gate)
    held.hold(60)
    held.hold(0)
    at[0] += AFTER_S + 0.1
    assert not held.over(gate)
