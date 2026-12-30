"""Read a script aloud into sound files: text in on stdin, a tar of WAV files out on stdout.

    python -m app.local.voice.read_aloud [--wpm 165] [--voice af_heart] [--limit 600] < script.json > sound.tar

    script.json   {"steps": ["First, ...", "Then, ..."], "say": {"evals": "ee-vals"}}     or only the list of steps
    sound.tar     step-01.wav, step-01.txt (the text as given, for another voice to fall back on), ..., steps.json (seconds and speed)

For a talk or a demo that is prepared before it is given: nothing is made while people watch. `say` tells how a word sounds.
Numbers, percentages, versions, times and dates are written out as words first, as for every voice (voxscribe.tts.spoken_form).

The voice is Kokoro, and never another in its place: a script is read by one voice from the first step to the last, at one speed.
That speed is found on the first step, so that all of it comes to about `--wpm` words a minute.

The text is the person's own script and not something the assistant says, so no gate judges it. It is written into no file here and
into no log, and an error names the step and never its words. All of the sound comes at the end or none does:

    exit 2   the script cannot be read             exit 4   a step could not be spoken
    exit 3   the voice is not on this computer     exit 5   it took longer than --limit seconds

It is a program of its own and not a part of the engine: it opens no port, uses no database, and its memory is free when it ends.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import re
import sys
import tarfile
import wave
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from app.local.voice import expression

RATE = 24_000
MOST_STEPS, MOST_CHARS = 40, 5_000          # of a script, and of one step
PIECE_CHARS = 200                           # a longer sentence is cut at a comma: long text is where a voice makes mistakes
SENTENCE_GAP_S, PART_GAP_S, PARAGRAPH_GAP_S = 0.32, 0.14, 0.7
EDGE_S = 0.01                               # each piece fades in and out this long, so that no join clicks
QUIET = 0.004                               # softer than this at either end of a piece is silence
SLOWEST, FASTEST = 0.7, 1.4                 # beyond these Kokoro sounds unnatural

Synthesise = Callable[[str, float], Awaitable["np.ndarray | None"]]


class Unreadable(ValueError):
    """The script is not one. Its text is not in the message."""


class Unspoken(RuntimeError):
    """A step could not be spoken."""


@dataclass(frozen=True)
class Spoken:
    text: str
    pcm: np.ndarray
    words: int

    @property
    def seconds(self) -> float:
        return len(self.pcm) / RATE


def script(raw: str) -> tuple[list[str], dict[str, str]]:
    """The steps, and how words are said."""
    try:
        found = json.loads(raw)
    except ValueError:
        raise Unreadable("the script is not JSON") from None
    steps, say = (found.get("steps"), found.get("say", {})) if isinstance(found, dict) else (found, {})
    if not isinstance(steps, list) or not steps or not all(isinstance(s, str) and s.strip() for s in steps):
        raise Unreadable("the script needs a list of steps, each a text")
    if len(steps) > MOST_STEPS:
        raise Unreadable(f"the script has more than {MOST_STEPS} steps")
    for n, step in enumerate(steps, 1):
        if len(step) > MOST_CHARS:
            raise Unreadable(f"step {n} is longer than {MOST_CHARS} characters")
    if not isinstance(say, dict) or not all(isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip() for k, v in say.items()):
        raise Unreadable("`say` needs words and how they sound")
    return steps, say


def pieces(step: str, say: Mapping[str, str] | None = None) -> list[tuple[str, float]]:
    """What the voice is given, piece by piece, and the silence after each. The last has none."""
    out: list[tuple[str, float]] = []
    for paragraph in filter(str.strip, re.split(r"\n\s*\n", step)):
        for word, sound in (say or {}).items():
            paragraph = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", lambda _m, s=sound: s, paragraph)
        said = " ".join(expression.voice_text(" ".join(paragraph.split()), expression.KOKORO, natural=False).split())
        for sentence in filter(None, re.split(r"(?<=[.!?])\s+(?=\S)", said)):
            out += [(part, PART_GAP_S) for part in _parts(sentence)]
            out[-1] = (out[-1][0], SENTENCE_GAP_S)
        if out:
            out[-1] = (out[-1][0], PARAGRAPH_GAP_S)
    if out:
        out[-1] = (out[-1][0], 0.0)
    return out


def _parts(sentence: str) -> list[str]:
    parts = [""]
    for bit in re.split(r"(?<=[,;:])\s+", sentence) if len(sentence) > PIECE_CHARS else [sentence]:
        if parts[-1] and len(parts[-1]) + len(bit) >= PIECE_CHARS:
            parts.append(bit)
        else:
            parts[-1] = f"{parts[-1]} {bit}".strip()
    return parts


def trimmed(pcm: np.ndarray) -> np.ndarray:
    """A piece without the silence around it, faded at both ends."""
    loud = np.flatnonzero(np.abs(pcm) > QUIET)
    if not len(loud):
        return pcm[:0]
    edge = int(EDGE_S * RATE)
    out = np.array(pcm[max(0, loud[0] - edge):loud[-1] + 1 + edge], dtype=np.float32)
    n = min(edge, len(out) // 2)
    if n:
        ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
        out[:n] *= ramp
        out[-n:] *= ramp[::-1]
    return out


async def speak(step: str, synthesise: Synthesise, speed: float, say: Mapping[str, str] | None = None) -> Spoken:
    sound, words = [], 0
    for text, gap in pieces(step, say):
        if not any(c.isalnum() for c in text):
            continue
        for _try in range(2):               # a busy computer may be too slow once
            pcm = await synthesise(text, speed)
            pcm = trimmed(pcm) if pcm is not None else None
            if pcm is not None and len(pcm):
                break
        else:
            raise Unspoken("the voice made no sound")
        sound += [pcm, np.zeros(int(gap * RATE), np.float32)]
        words += len(text.split())
    if not sound:
        raise Unspoken("there is nothing to say")
    return Spoken(step, np.concatenate(sound), words)


async def read(steps: Sequence[str], synthesise: Synthesise, *, wpm: int, say: Mapping[str, str] | None = None) -> tuple[list[Spoken], float]:
    """Every step in one voice and at one speed, and that speed."""
    async def spoken(n: int, speed: float) -> Spoken:
        try:
            return await speak(steps[n], synthesise, speed, say)
        except Unspoken as exc:
            raise Unspoken(f"step {n + 1}: {exc}") from None

    first = await spoken(0, 1.0)
    speed = min(FASTEST, max(SLOWEST, wpm / (first.words * 60 / first.seconds)))
    return [await spoken(n, speed) for n in range(len(steps))], speed


def wav(pcm: np.ndarray) -> bytes:
    raw = io.BytesIO()
    with wave.open(raw, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(pcm, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    return raw.getvalue()


def packed(spoken: Sequence[Spoken], speed: float) -> bytes:
    """The tar with everything in it, made in memory."""
    about = {"speed": round(speed, 3), "steps": [{"file": f"step-{n:02}.wav", "seconds": round(s.seconds, 1), "wordsPerMinute": round(s.words * 60 / s.seconds)}
                                                 for n, s in enumerate(spoken, 1)]}
    files = {"steps.json": json.dumps(about, indent=2).encode()}
    for n, s in enumerate(spoken, 1):
        files[f"step-{n:02}.wav"], files[f"step-{n:02}.txt"] = wav(s.pcm), s.text.encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o600
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def main(argv: list[str] | None = None) -> int:
    from app.local import tts_engine

    parser = argparse.ArgumentParser(prog="python -m app.local.voice.read_aloud", description=__doc__.split("\n\n")[0])
    parser.add_argument("--wpm", type=int, default=165, choices=range(110, 221), metavar="110-220", help="words a minute (default: 165)")
    parser.add_argument("--voice", default=tts_engine.KOKORO_VOICE, help="Kokoro voice (default: KOKORO_VOICE, else af_heart)")
    parser.add_argument("--limit", type=float, default=600.0, help="seconds it may take in all (default: 600)")
    args = parser.parse_args(argv)
    logging.disable(logging.CRITICAL)           # a library's error could carry the text

    def failed(code: int, why: str) -> int:
        print(f"read_aloud: {why}", file=sys.stderr)
        return code

    if sys.stdout.isatty():
        return failed(2, "the sound goes to stdout: send it to a file or to tar")
    try:
        steps, say = script(sys.stdin.read())
    except (Unreadable, UnicodeDecodeError) as exc:
        return failed(2, str(exc) if isinstance(exc, Unreadable) else "the script is not UTF-8 text")
    if not tts_engine.kokoro_available():
        return failed(3, "the voice Kokoro is not on this computer")

    async def synthesise(text: str, speed: float) -> np.ndarray | None:
        return await tts_engine.synthesize_kokoro(text, voice=args.voice, speed=speed)

    async def within() -> tuple[list[Spoken], float]:
        async with asyncio.timeout(args.limit):
            return await read(steps, synthesise, wpm=args.wpm, say=say)

    try:
        spoken, speed = asyncio.run(within())
    except TimeoutError:
        return failed(5, f"it took longer than {args.limit:g} seconds")
    except Unspoken as exc:
        return failed(4, str(exc))
    except Exception as exc:  # noqa: BLE001 - only its type is told
        return failed(4, f"the voice failed ({type(exc).__name__})")
    sys.stdout.buffer.write(packed(spoken, speed))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
