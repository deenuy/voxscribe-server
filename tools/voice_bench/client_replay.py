#!/usr/bin/env python3
"""Replay recorded callers through the whole voice client. No microphone and no speaker are opened.

    uv run --extra all --extra caramel python tools/voice_bench/client_replay.py \\
        --clips <folder with G01-01.wav ...> --greetings 10 --out <folder>

Everything is the real client: the audio engine with its echo canceller, the wake gate, the
recognizers, turn-taking, interruption, the link and the Caramel voice. Two things stand in:

  Room      in place of the sound library. It delivers capture 32 ms at a time in real time: room
            noise, the caller's clip, the cues and an echo of whatever the client plays. It keeps
            each sound on its own track of one recording
  FakeEngine  the engine of the tests, which follows the contract of POST /v1/voice/turns

Times are read off the recording: from the last sample of the caller's speech to the first sample
the client plays. Prints counts, times and verdicts, never what was heard. The recordings hold
synthetic voices only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import threading
import time
import types
import wave
from difflib import SequenceMatcher
from math import gcd
from pathlib import Path
from statistics import median

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

RATE = 16_000
CHUNK = 512
ROOM_RMS = 0.0015
ECHO_GAIN = 0.08            # what a laptop microphone hears of its own speaker
ECHO_DELAY_S = 0.04
CUE_GAIN = 0.15
CALLER_PEAK = 0.35
OUTPUT_LATENCY_S = 0.03
HEARD = 0.004               # a sample above this is sound on a track


class Room:
    """The sound library's place: `InputStream`, `OutputStream` and the cue player."""

    PortAudioError = type("PortAudioError", (Exception,), {})

    def __init__(self, seconds: float = 900) -> None:
        n = int(seconds * RATE)
        self.caller, self.client, self.cues = (np.zeros(n, dtype=np.float32) for _ in range(3))
        self.noise = np.random.default_rng(0).normal(0, ROOM_RMS, n).astype(np.float32)
        self.began = time.monotonic()
        self.client_end = 0

    def now(self) -> int:
        return int((time.monotonic() - self.began) * RATE)

    def say(self, pcm: np.ndarray, at: int | None = None) -> tuple[int, int]:
        """Put a caller in the room, from now or from `at`. (first, last) sample of the speech."""
        start = self.now() + RATE // 10 if at is None else at
        self.caller[start:start + len(pcm)] += pcm
        loud = np.nonzero(np.abs(pcm) > 0.02 * np.abs(pcm).max())[0]
        return start + int(loud[0]), start + int(loud[-1])

    def _heard(self, a: int, b: int) -> np.ndarray:
        d = int(ECHO_DELAY_S * RATE)
        out = self.noise[a:b] + self.caller[a:b] + self.cues[a:b] * CUE_GAIN
        if a >= d:
            out = out + ECHO_GAIN * self.client[a - d:b - d]
        return out.astype(np.float32)

    def cue(self, args, **_kw) -> None:
        from app.local.voice.adapters.audio_portaudio import _cue_samples

        samples, rate = _cue_samples(args[1])
        pcm = resample((samples / np.abs(samples).max()).astype(np.float32), int(rate))
        at = self.now()
        self.cues[at:at + len(pcm)] += pcm
        time.sleep(len(pcm) / RATE)

    def InputStream(self, *, callback, blocksize, **_kw):
        room, stop = self, threading.Event()

        def run() -> None:
            at = room.now()
            while not stop.is_set():
                wait = (at + blocksize - room.now()) / RATE
                if wait > 0:
                    time.sleep(wait)
                callback(room._heard(at, at + blocksize)[:, None], blocksize, None, None)
                at += blocksize

        return _Stream(run, stop)

    def OutputStream(self, *, samplerate, **_kw):
        return _Speaker(self, int(samplerate))

    def save(self, path: Path) -> None:
        end = self.now()
        mix = np.clip(self.noise[:end] + self.caller[:end] + self.client[:end]
                      + self.cues[:end] * CUE_GAIN, -1, 1)
        with wave.open(str(path), "wb") as w:
            w.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            w.writeframes((mix * 32767).astype("<i2").tobytes())


class _Stream:
    def __init__(self, run, stop) -> None:
        self._thread, self._stop = threading.Thread(target=run, daemon=True), stop

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    abort = close = stop


class _Speaker:
    def __init__(self, room: Room, rate: int) -> None:
        self.room, self.rate = room, rate

    def start(self) -> None:
        pass

    stop = abort = close = start

    def write(self, pcm) -> None:
        room = self.room
        x = resample(np.asarray(pcm, dtype=np.float32), self.rate)
        at = max(room.client_end, room.now() + int(OUTPUT_LATENCY_S * RATE))
        room.client[at:at + len(x)] += x
        room.client_end = at + len(x)
        ahead = (room.client_end - room.now()) / RATE - OUTPUT_LATENCY_S
        if ahead > 0:
            time.sleep(ahead)       # as PortAudio's blocking write does


def resample(x: np.ndarray, rate: int) -> np.ndarray:
    if rate == RATE:
        return x
    from scipy.signal import resample_poly

    g = gcd(rate, RATE)
    return resample_poly(x, RATE // g, rate // g).astype(np.float32)


def clip(folder: Path, name: str) -> np.ndarray:
    with wave.open(str(folder / f"{name}.wav")) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
        x = resample(x, w.getframerate())
    return x * (CALLER_PEAK / float(np.abs(x).max()))


def words(text: str) -> str:
    return " ".join(re.findall(r"[a-z']+", text.lower()))


async def until(cond, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        await asyncio.sleep(0.01)
    return bool(cond())


async def replay(args) -> dict:
    from app.local.voice.adapters import audio_portaudio
    from app.local.voice.capture_watchdog import CaptureWatchdog
    from app.local.voice_client import ports as client_ports
    from app.local.voice_client.client import VoiceClient
    from app.local.voice_client.link import EngineLink
    from app.local.voice_client.main import voice_settings
    from tests.voice_client.fake_engine import FakeEngine, done, sentence

    room = Room()
    sys.modules["sounddevice"] = room                      # no real device can be reached
    audio_portaudio.subprocess = types.SimpleNamespace(run=room.cue)

    first = "I'm doing well, thanks for asking."
    second = "How has your day been so far?"
    think = args.engine_ms / 1000
    engine = FakeEngine()
    engine.turns = _Endless(lambda: [think, sentence(0, first), 0.2, sentence(1, second),
                                     done(end=True)])
    await engine.up()
    settings, config = voice_settings()
    link = EngineLink(engine.address)
    sent: list[dict] = []
    client = VoiceClient(link, sent.append, config=config,
                         build=lambda: client_ports.build_ports(settings, link),
                         watchdog=lambda p, heard: CaptureWatchdog(p.audio_in.engine,
                                                                   on_event=heard,
                                                                   default_input=lambda: 1))
    began = time.monotonic()
    await client.start()
    out: dict = {"machine_load": round(os.getloadavg()[0], 1), "engine_ms": args.engine_ms,
                 "pause_s": config.end_of_turn_pause_s, "loaded_s": round(time.monotonic() - began, 1), "voice": None}
    await client.command("arm", {})
    if not await until(lambda: client.status == "ready", 10):
        raise SystemExit(f"the client is not ready: {client.status}")
    out["voice"] = client.host.ports.talker.status.voice
    await asyncio.sleep(4.5)                               # the room is learned

    def spoken(since: int) -> np.ndarray:
        return np.nonzero(np.abs(room.client[since:room.now() + RATE]) > HEARD)[0] + since

    async def ask(pcm, *, wait: float = 60) -> dict:
        """One wake phrase and request in one breath, to the end of the conversation."""
        asked, mark = len(engine.asked), len(sent)
        _, said_until = room.say(pcm)
        await until(lambda: client.status == "listening", 12)
        await until(lambda: client.status != "listening", wait)
        track = spoken(said_until)
        return {
            "asked": [words(a["text"]) for a in engine.asked[asked:]],
            "wakes": sum(m["event"] == "state" and m["status"] == "listening"
                         for m in sent[mark:]),
            "first_audio_ms": round((track[0] - said_until) * 1000 / RATE) if len(track) else None,
            "spoke_early": bool(len(spoken(said_until - len(pcm)))
                                and spoken(said_until - len(pcm))[0] < said_until),
            "replies": [m["data"]["text"] for m in sent[mark:]
                        if m["event"] == "wake.reply" and m["data"]["phase"] == "done"],
            "track": (int(track[0]), int(track[-1])) if len(track) else None}

    # ── the first request, said in the same breath as the wake phrase ────────
    rows = []
    for i in range(args.greetings):
        row = await ask(clip(args.clips, f"G01-0{i % 3 + 1}"))
        row["right"] = bool(row["track"]) and (row["asked"] == ["how are you"] and row["wakes"] == 1
                        and row["replies"] == [f"{first} {second}"] and not row["spoke_early"])
        rows.append(row)
        print(f"greeting {i + 1}: right={row['right']} first_audio_ms={row['first_audio_ms']} "
              f"requests={len(row['asked'])} words={[len(a.split()) for a in row['asked']]}",
              flush=True)
        await asyncio.sleep(2.0)
    times = [r["first_audio_ms"] for r in rows if r["first_audio_ms"] is not None]
    out["machine_load_after"] = round(os.getloadavg()[0], 1)
    out["greetings"] = {"right": sum(r["right"] for r in rows), "of": len(rows),
                        "first_audio_ms": {"median": median(times), "max": max(times),
                                           "min": min(times)} if times else None}

    # ── the wake phrase, a pause, then the request ───────────────────────────
    whole = clip(args.clips, "G01-02")
    level = np.convolve(np.abs(whole), np.ones(800) / 800, "same")
    loud = int(np.nonzero(level > 0.02)[0][0])
    cut = loud + RATE // 2 + int(np.argmin(level[loud + RATE // 2:loud + 5 * RATE // 4]))
    out["request_after_a_pause"] = {}
    for pause in args.pauses:
        quiet = np.zeros(int(pause * RATE), dtype=np.float32)
        row = await ask(np.concatenate([whole[:cut], quiet, whole[cut:]]))
        out["request_after_a_pause"][str(pause)] = {
            "right": row["asked"] == ["how are you"], "first_audio_ms": row["first_audio_ms"]}
        print(f"pause {pause}: {out['request_after_a_pause'][str(pause)]}", flush=True)
        await asyncio.sleep(2.0)

    # ── a longer first request keeps its middle ──────────────────────────────
    row = await ask(clip(args.clips, args.long))
    heard = row["asked"][0].split() if row["asked"] else []
    out["long_request"] = {"words_heard": len(heard), "requests": len(row["asked"]),
                           "first_audio_ms": row["first_audio_ms"]}
    await asyncio.sleep(2.0)

    # ── what the client said is what the engine sent, in one voice ───────────
    def wrong(track) -> int:
        a, b = track
        got = client.host.ports.recognizer.transcribe(room.client[a - 1600:b + 1600]).text
        x, y = words(got).split(), words(f"{first} {second}").split()
        return max(len(x), len(y)) - sum(m.size for m in SequenceMatcher(
            None, x, y, autojunk=False).get_matching_blocks())

    out["words_said_differently"] = [
        await asyncio.to_thread(wrong, r["track"]) for r in rows if r["track"]]
    out["pitch_hz"] = [round(pitch(room.client[r["track"][0]:r["track"][1]])) for r in rows
                       if r["track"]]
    out["other_voices_loaded"] = sorted(m for m in sys.modules if m.startswith("kokoro"))

    # ── interruption ─────────────────────────────────────────────────────────
    story = "Once there was a small boat on a wide lake, and it went out every morning before dawn."
    interrupted = _Endless(lambda: [sentence(i, story) for i in range(4)] + ["hang"])
    ending = [sentence(0, "Of course."), done(end=True)]
    engine.turns = _Then([interrupted.pop(0)], ending)
    asked = len(engine.asked)
    _, said_until = room.say(clip(args.clips, "G01-02"))
    await until(lambda: len(spoken(said_until)) > 0 and room.now() - spoken(said_until)[0]
                > 3 * RATE, 15)
    began_at, _ = room.say(clip(args.clips, "L01-02"))
    await until(lambda: engine.dropped > 0, 6)
    await asyncio.sleep(0.5)
    out["interruption"] = {     # negative: it stopped before the person spoke
        "voice_stopped_after_ms": round(int(spoken(said_until)[-1] - began_at) * 1000 / RATE),
        "engine_told": engine.dropped == 1}
    await until(lambda: client.status == "ready", 30)
    out["interruption"]["interjection_was_the_next_turn"] = len(engine.asked) - asked == 2
    await asyncio.sleep(2.0)

    # ── the engine goes away and comes back ──────────────────────────────────
    engine.turns = _Endless(lambda: [think, sentence(0, first), sentence(1, second),
                                     done(end=True)])
    await engine.down()
    await until(lambda: client.status == "engine_unreachable", 20)
    was = client.status
    config_idle = client.host.config.conv_idle_s
    _, said_until = room.say(clip(args.clips, "G01-03"))
    line = client_ports.UNAVAILABLE_LINE
    await until(lambda: any(m["event"] == "wake.reply" and m["data"]["phase"] == "done"
                            and m["data"]["text"] == line for m in sent), 15)
    track = spoken(said_until)
    await client.command("stop", {})
    await engine.up()
    await until(lambda: client.status == "ready", 15)
    await asyncio.sleep(1.0)
    row = await ask(clip(args.clips, "G01-01"))
    out["engine_down"] = {
        "shown": was, "line_after_ms": round((track[0] - said_until) * 1000 / RATE)
        if len(track) else None, "answered_when_back": row["asked"] == ["how are you"]
        and bool(row["replies"]), "idle_s": config_idle}

    args.out.mkdir(parents=True, exist_ok=True)
    room.save(args.out / "client_replay.wav")
    await client.stop()
    await engine.down()
    return out


def pitch(x: np.ndarray) -> float:
    """Median pitch of the voiced frames: one voice stays in one range."""
    found = []
    for i in range(0, len(x) - 1024, 512):
        f = x[i:i + 1024] * np.hanning(1024)
        if np.sqrt((f ** 2).mean()) < 0.01:
            continue
        ac = np.correlate(f, f, "full")[1023:]
        lo, hi = RATE // 350, RATE // 70
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > 0.4 * ac[0]:
            found.append(RATE / k)
    return float(median(found)) if found else 0.0


class _Endless(list):
    """A turn script that never runs out."""

    def __init__(self, make) -> None:
        super().__init__([None])
        self._make = make

    def pop(self, _index=0):
        return self._make()


class _Then(list):
    def __init__(self, first, then) -> None:
        super().__init__([*first, then, then, then])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--clips", type=Path, required=True)
    p.add_argument("--greetings", type=int, default=10)
    p.add_argument("--long", default="C01-01", help="a longer first request")
    p.add_argument("--pauses", type=float, nargs="*", default=[0.2, 0.4, 0.8, 1.2, 1.6, 2.0],
                   help="seconds between the wake phrase and the request")
    p.add_argument("--engine-ms", type=int, default=0,
                   help="how long the engine takes to its first sentence")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    from app.local.voice_client.main import install_log

    args.out.mkdir(parents=True, exist_ok=True)
    install_log("info")
    logging.getLogger().handlers[0].setStream((args.out / "client.log").open("w"))
    result = asyncio.run(replay(args))
    (args.out / "result.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
