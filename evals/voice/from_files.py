"""The voice client on sound from files, against an engine that runs: from the last word to the first sound.

    VOXSCRIBE_ENGINE_URL=... VOXSCRIBE_ENGINE_TOKEN=... uv run python -m evals.voice.from_files script.json

The microphone is a file in real time and the loudspeaker is nobody: neither device is opened. Everything between them is
the client's own: the turn detector, the recognizer, the connection, the engine and the voice. There is no room, no echo
and no person, so a figure from here says how long the machine takes and not how well it understands people. Its turns are
marked `synthetic` in the engine's traces.

A script is a list of conversations, and each a list of lines: {"wav": path to 16 kHz mono, "after": seconds of silence
before it, "over": seconds into the reply before (to interrupt it)}. The next line waits until the reply is over. What is
printed holds the line's number and times, no words.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import sys
import time
import wave
from collections import deque
from pathlib import Path

import numpy as np

RATE, CHUNK = 16_000, 512
ROOM = 0.0006                   # the noise of a quiet room (RMS)
QUIET_S = 1.2                   # the reply is over when nothing plays for this long
GIVE_UP_S = 25.0


def read(path: str) -> np.ndarray:
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("a line has to be 16 kHz, mono, 16 bit")
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


class Microphone:
    sample_rate = RATE

    def __init__(self) -> None:
        self._queues: list[asyncio.Queue] = []
        self._line: deque[np.ndarray] = deque()
        self._noise = np.random.default_rng(0)
        self._task: asyncio.Task | None = None
        self.last_word = 0.0            # when the last sound of a line was given out

    async def start(self) -> None:
        self._task = self._task or asyncio.create_task(self._run())

    async def stop(self) -> None:
        pass

    def subscribe(self) -> asyncio.Queue:
        self._queues.append(asyncio.Queue())
        return self._queues[-1]

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        if queue in self._queues:
            self._queues.remove(queue)

    def capture_muted(self) -> bool:
        return False

    def speak(self, pcm: np.ndarray) -> None:
        loud = np.flatnonzero(np.abs(pcm) > 0.01)
        pcm = pcm[: loud[-1] + 1]       # the end of the last word, and not of the file
        self._line.extend(np.pad(pcm[i:i + CHUNK], (0, max(0, CHUNK - len(pcm[i:i + CHUNK])))) for i in range(0, len(pcm), CHUNK))

    @property
    def speaking(self) -> bool:
        return bool(self._line)

    async def _run(self) -> None:
        due = time.monotonic()
        while True:
            sound = self._line.popleft() if self._line else None
            chunk = self._noise.normal(0, ROOM, CHUNK).astype(np.float32) + (0 if sound is None else sound)
            if sound is not None:
                self.last_word = time.monotonic()
            for q in list(self._queues):
                q.put_nowait(chunk.astype(np.float32))
            due += CHUNK / RATE
            await asyncio.sleep(max(0, due - time.monotonic()))


class Nobody:
    """The loudspeaker: as long as the sound would last, and silent."""

    available = True

    def __init__(self) -> None:
        self._until, self._stopped = 0.0, 0
        self.first: float | None = None     # the first sound since it was last looked at
        self.stopped_at: float | None = None

    @property
    def is_playing(self) -> bool:
        return time.monotonic() < self._until

    def _add(self, pcm, rate: int) -> None:
        now = time.monotonic()
        self.first = self.first or now
        self._until = max(now, self._until) + len(pcm) / rate

    async def play(self, pcm, sample_rate: int) -> None:
        self._add(pcm, sample_rate)

    async def play_clause(self, clause, *, on_played=None) -> None:
        turn = self._stopped
        async for chunk in clause.audio:
            if self._stopped != turn:
                return
            self._add(chunk, clause.sample_rate)

        async def end() -> None:
            await asyncio.sleep(max(0, until - time.monotonic()))
            if self._stopped == turn and on_played is not None:
                on_played()

        until = self._until
        self._end = asyncio.create_task(end())

    async def play_file(self, path: str) -> None:
        pass

    def stop_playback(self) -> None:
        self._stopped += 1
        self._until = 0.0
        self.stopped_at = time.monotonic()

    def playback_ref(self) -> np.ndarray:
        return np.zeros(0, dtype=np.float32)


async def hold(host, lines: list[dict]) -> list[dict]:
    """One conversation. For each line: `wait_ms` from the last word to the first sound, `stop_ms` for one that interrupts."""
    mic, nobody, out = host.ports.audio_in, host.ports.audio_out, []
    await mic.start()
    talk = asyncio.create_task(host.run_session(mic.subscribe(), score=0.9, detector="file"))
    try:
        for line in lines:
            await asyncio.sleep(line.get("after", 0.8))
            pcm, begun = read(line["wav"]), time.monotonic()
            over = nobody.is_playing
            nobody.first = nobody.stopped_at = None
            mic.speak(pcm)
            while mic.speaking:
                await asyncio.sleep(0.005)
            last, got = mic.last_word, {}
            early = nobody.first is not None and not over           # it answered before the line was over
            if over:
                nobody.first = None if nobody.stopped_at is None else nobody.first
                got["stop_ms"] = None if nobody.stopped_at is None else round((nobody.stopped_at - begun) * 1000)
            while (nobody.first is None or nobody.first < last) and time.monotonic() - last < GIVE_UP_S and not talk.done():
                if nobody.first is not None and nobody.first < last:
                    nobody.first = None
                await asyncio.sleep(0.005)
            out.append(got | {"wait_ms": None if nobody.first is None else round((nobody.first - last) * 1000), "answered_early": early})
            if (into := line.get("next_over")) is not None:
                await asyncio.sleep(into)
                continue
            quiet = time.monotonic()
            while time.monotonic() - quiet < QUIET_S and not talk.done():
                quiet = time.monotonic() if nobody.is_playing else quiet
                await asyncio.sleep(0.02)
    finally:
        host._open is not None and host._open.request_stop()
        await asyncio.wait({talk}, timeout=10)
        talk.cancel()
    return out


async def main(argv: list[str]) -> int:
    from voxscribe.profile.loader import load_profile

    from app.local.voice_client.alone import Alone
    from app.local.voice_client.host import ClientHost
    from app.local.voice_client.link import EngineLink, read_address
    from app.local.voice_client.main import voice_settings
    from app.local.voice_client.ports import build_ports

    os.environ["VOXSCRIBE_SOUND_SOURCE"] = "synthetic"
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(message)s")        # counts and codes, no words
    script = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    settings, config = voice_settings()
    link = EngineLink(read_address(os.environ))
    alone = Alone(settings, load_profile(None)) if settings.answer_alone else None
    ports = await asyncio.to_thread(build_ports, settings, link, alone)
    ports = dataclasses.replace(ports, audio_in=Microphone(), audio_out=Nobody())
    await ports.talker.warm()
    host = ClientHost(config, ports, publish=lambda _kind, _data: None)
    for n, lines in enumerate(script):
        for i, got in enumerate(await hold(host, lines)):
            print(json.dumps({"conversation": n, "line": i, "name": lines[i].get("name"), **got}), flush=True)
    await asyncio.sleep(1)
    await link.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
