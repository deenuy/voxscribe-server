"""Does each voice say what it was given? The round-trip check.

    python -m app.local.voice.fidelity --provider kokoro --provider caramel
        [--register senior_care] [--step off] [--table off] [--clips DIR] [--json FILE] [--all]

Each clause of the fidelity battery (shipped with voxscribe-core, one list per product register)
is turned into the text the voice is given, synthesized by that provider's own adapter, decoded
by the engine's recognizer model, and compared word for word with the clause's spoken form, which
was written by hand. The scorer ignores spelling ("3 p.m." and "three PM" are the same words) and
marks a difference critical when it touches a number, a date, a time or a dose word. A clause
of which half or more was not heard back (nothing recognized, or other words altogether) is
critical too, whatever its words: it was not said as given.

    --step off    give the voice the text as written, digits and symbols included
    --table off   write numbers out as words but skip the pronunciation table
    --clips DIR   write a WAV for every clause with any difference, and a list of them, so a
                  person can listen: a count cannot tell a voice's error from the recognizer's
    --all         print every clause with a difference, not only the critical ones

Exit status: 0 when no clause has a critical difference, 1 when one has, 2 when a voice could not
run here. The battery is made-up text: nothing a person said is read, written or logged. This
loads the speech models, so it is for a person to run, not for the engine or the tests.

The recognizer is told not to write digits or currency signs, so it spells numbers as it hears
them; apart from that it is the model the engine listens with (VOXSCRIBE_ASR_MODEL). A clause
that comes back critical is decoded a second time with digits allowed, and that second hearing is
printed beside the first: when the two disagree the recognizer is unsure, and the clause is one
to listen to. The second hearing never clears a clause; the exit status goes by the first.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import time
import unicodedata
import wave
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from voxscribe.tts import fidelity as battery
from voxscribe.tts.spoken_form import spoken_form

from app.local.voice import expression

CURRENCY_MARKS = "%$£€¢"
MISSED_SHARE = 0.5        # this share of a clause's words changed or dropped: not said as given
BEAM_SIZE = 5
OK, CRITICAL, CANNOT_RUN = 0, 1, 2

Synthesise = Callable[[str], Awaitable[np.ndarray | None]]   # None: this voice did not speak it
Recognise = Callable[[np.ndarray, int], str]
ToVoice = Callable[[str], str]


@dataclass(frozen=True)
class Result:
    provider: str
    register: str
    clause: battery.Clause
    given: str                      # the text the voice was given
    heard: str                      # what the recognizer wrote
    score: battery.Score | None     # None: this voice did not speak the clause
    seconds: float                  # length of the audio
    second: str = ""                # a critical clause heard again, digits allowed
    second_score: battery.Score | None = None

    @property
    def spoken(self) -> bool:
        return self.score is not None

    @property
    def garbled(self) -> bool:
        """Half or more of the clause's words were changed or dropped."""
        return self.score is not None and _garbled(self.score)

    @property
    def critical(self) -> bool:
        return self.score is not None and (not self.score.ok or self.garbled)

    @property
    def second_agrees(self) -> bool | None:
        """Whether the second hearing is critical too; None when there was none."""
        if self.second_score is None:
            return None
        return not self.second_score.ok or _garbled(self.second_score)


def _garbled(score: battery.Score) -> bool:
    if not score.words:
        return False
    missed = sum(d.kind != "added" for d in score.differences)
    return missed >= MISSED_SHARE * score.words


def to_voice(provider: str, register: str, *, step: bool = True, table: bool = True) -> ToVoice:
    """What the engine hands `provider`'s voice in a session of `register`'s product: numbers
    written out, then the voice's pronunciation entries, in the product's default style."""
    natural = register in expression.NATURAL_MODES

    def render(text: str) -> str:
        if not step:
            return text
        return expression.voice_text(text, provider, natural=natural) if table else spoken_form(text)
    return render


def wav_bytes(pcm: np.ndarray, rate: int) -> bytes:
    samples = (np.clip(np.asarray(pcm, dtype=np.float32), -1.0, 1.0) * 32767).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return out.getvalue()


async def check(provider: str, registers: Iterable[str], synthesise: Synthesise,
                recognise: Recognise, *, rate: int, step: bool = True, table: bool = True,
                clips: Path | None = None, second: Recognise | None = None) -> list[Result]:
    """Every clause of `registers` through one voice and back. With `clips`, the audio of each
    clause that came back different is written to `clips/<provider>/<clause id>.wav`. With
    `second`, a clause that came back critical is heard once more by that recognizer."""
    done: list[Result] = []
    for register in registers:
        render = to_voice(provider, register, step=step, table=table)
        for clause in battery.battery(register):
            given = render(clause.text)
            pcm = await synthesise(given)
            if pcm is None or not len(pcm):
                done.append(Result(provider, register, clause, given, "", None, 0.0))
                continue
            heard = recognise(pcm, rate)
            result = Result(provider, register, clause, given, heard,
                            battery.score(clause.spoken, heard), len(pcm) / rate)
            if second is not None and result.critical:
                again = second(pcm, rate)
                result = replace(result, second=again,
                                 second_score=battery.score(clause.spoken, again))
            done.append(result)
            if clips is not None and result.score.differences:
                folder = clips / provider
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"{clause.id}.wav").write_bytes(wav_bytes(pcm, rate))
    return done


def _describe(diff: battery.Difference) -> str:
    mark = " (critical)" if diff.critical else ""
    if diff.kind == "added":
        return f'added "{diff.heard}"{mark}'
    if diff.kind == "dropped":
        return f'dropped "{diff.expected}"{mark}'
    return f'"{diff.expected}" heard as "{diff.heard}"{mark}'


def report(results: list[Result], *, show_all: bool = False,
           echo: Callable[[str], None] = print) -> int:
    """Print the table and the clauses to listen to. Returns the exit status."""
    status = OK
    providers = list(dict.fromkeys(r.provider for r in results))
    registers = list(dict.fromkeys(r.register for r in results))
    echo(f"{'voice':<9}{'register':<13}{'clauses':>8}{'words':>7}{'differ':>8}"
         f"{'critical clauses':>18}{'in both hearings':>18}{'clauses with added words':>26}"
         f"{'not spoken':>12}")
    for provider in providers:
        for register in registers + ["all"]:
            rows = [r for r in results if r.provider == provider
                    and (register == "all" or r.register == register)]
            scored = [r for r in rows if r.spoken]
            echo(f"{provider:<9}{register:<13}{len(rows):>8}"
                 f"{sum(r.score.words for r in scored):>7}"
                 f"{sum(len(r.score.differences) for r in scored):>8}"
                 f"{sum(r.critical for r in scored):>18}"
                 f"{sum(r.critical and r.second_agrees is not False for r in scored):>18}"
                 f"{sum(bool(r.score.added) for r in scored):>26}"
                 f"{len(rows) - len(scored):>12}")
            if register == "all" and (len(scored) < len(rows) or any(r.critical for r in scored)):
                status = CRITICAL
    for r in results:
        if not r.spoken:
            echo(f"\n{r.provider} {r.clause.id}: not spoken by this voice")
            continue
        if not (r.critical or (show_all and r.score.differences)):
            continue
        echo(f"\n{r.provider} {r.clause.id}{' CRITICAL' if r.critical else ''}")
        echo(f"  written: {r.clause.text}")
        echo(f"  given  : {r.given}")
        echo(f"  heard  : {r.heard}")
        if r.second_score is not None:
            echo(f"  again  : {r.second}"
                 f"{'' if r.second_agrees else '  (not critical in this hearing)'}")
        if r.garbled:
            echo("  half or more of the clause was not heard back")
        echo("  " + "; ".join(_describe(d) for d in r.score.differences))
    return status


def as_json(results: list[Result]) -> list[dict]:
    return [{
        "provider": r.provider, "register": r.register, "id": r.clause.id,
        "written": r.clause.text, "spoken": r.clause.spoken, "given": r.given, "heard": r.heard,
        "spoken_by_this_voice": r.spoken, "seconds": round(r.seconds, 2),
        "words": r.score.words if r.score else 0, "critical": r.critical,
        "garbled": r.garbled, "heard_again": r.second, "critical_again": r.second_agrees,
        "differences": [{"kind": d.kind, "expected": d.expected, "heard": d.heard,
                         "critical": d.critical, "leading": d.leading}
                        for d in (r.score.differences if r.score else ())],
    } for r in results]


def write_listening_list(results: list[Result], clips: Path) -> None:
    """The clauses whose audio was written, with what was given and what was heard."""
    lines = []
    for r in results:
        if r.spoken and r.score.differences:
            lines += [f"{r.provider}/{r.clause.id}.wav{'  CRITICAL' if r.critical else ''}",
                      f"  given: {r.given}", f"  heard: {r.heard}"]
            lines += [f"  again: {r.second}"] if r.second_score is not None else []
            lines.append("")
    clips.mkdir(parents=True, exist_ok=True)
    (clips / "listen.txt").write_text("\n".join(lines))


# ── The real voices and the real recognizer ─────────────────────────────────

def recogniser(settings) -> tuple[Recognise, Recognise]:
    """The engine's recognizer model, decoding one clip, twice over: first with digits and
    currency signs suppressed, so numbers come back as the words that were heard, and second as
    the engine itself decodes, digits allowed."""
    from faster_whisper import WhisperModel
    from faster_whisper.tokenizer import Tokenizer
    from voxscribe.speech.resample import resample

    model = WhisperModel(settings.asr_model, device=settings.asr_device,
                         compute_type=settings.asr_compute_type)
    tokens = Tokenizer(model.hf_tokenizer, model.model.is_multilingual, task="transcribe",
                       language=settings.asr_language)
    numerals = [i for i in range(tokens.eot) if any(_numeral(c) for c in tokens.decode([i]))]

    def decode(pcm: np.ndarray, rate: int, suppress: list[int]) -> str:
        audio = resample(np.asarray(pcm, dtype=np.float32), rate).astype(np.float32)
        segments, _ = model.transcribe(audio, language=settings.asr_language,
                                       beam_size=BEAM_SIZE, suppress_tokens=suppress)
        return " ".join(s.text.strip() for s in segments)

    def in_words(pcm: np.ndarray, rate: int) -> str:
        return decode(pcm, rate, [-1, *numerals])

    def with_digits(pcm: np.ndarray, rate: int) -> str:
        return decode(pcm, rate, [-1])
    return in_words, with_digits


def _numeral(char: str) -> bool:
    """A digit in any script, a fraction or superscript glyph, or a currency or percent sign."""
    return char in CURRENCY_MARKS or unicodedata.category(char) in ("Nd", "No", "Nl")


class _NotThisVoice:
    """Stands behind Caramel where Kokoro would: a clause that reaches it was not spoken by the
    voice under test, and is reported that way instead of being scored as if it had been."""

    def __init__(self, rate: int) -> None:
        self.sample_rate = rate
        self.used = 0

    async def stream(self, text: str):
        self.used += 1
        yield np.zeros(0, dtype=np.float32)

    async def synthesize(self, text: str) -> np.ndarray:
        self.used += 1
        return np.zeros(0, dtype=np.float32)

    fixed = synthesize

    async def warm(self) -> None:
        return None


async def kokoro_voice() -> tuple[Synthesise | None, str]:
    """(synthesise, why not). The text is given to Kokoro as it stands: `check` has already made
    it the text the voice is given. Kokoro's own audio, not tts_engine.synthesize, which speaks
    with the system voice when Kokoro fails: such a clause is not spoken by this voice."""
    from app.local import tts_engine

    if not tts_engine.kokoro_available():
        return None, "the Kokoro model files are not installed"

    async def synthesise(text: str):
        return await tts_engine.synthesize_kokoro(text)
    return synthesise, ""


async def caramel_voice(settings) -> tuple[Synthesise | None, str]:
    from app.local import tts_engine
    from app.local.voice import voice_provider
    from app.local.voice.adapters.tts_caramel import CaramelTalker, ClauseCutOff

    reason = voice_provider.preflight(settings)
    if reason:
        return None, reason
    other = _NotThisVoice(tts_engine.PLAYBACK_RATE_HZ)
    talker = CaramelTalker(weights_dir=voice_provider.weights_dir(settings), fallback=other,
                           voice=settings.caramel_voice,
                           voices_dir=getattr(settings, "caramel_voices_dir", "") or None,
                           memory_limit_gb=float(settings.caramel_memory_limit_gb),
                           pronounce=lambda text: text)
    await talker.warm()
    if talker.status.active != voice_provider.CARAMEL:
        return None, talker.status.reason or "the Caramel voice did not load"

    async def synthesise(text: str):
        before = other.used
        try:
            chunks = [np.asarray(c, dtype=np.float32) async for c in talker.stream(text)]
        except ClauseCutOff:            # stopped part way: in a session it is not heard either
            return None
        if other.used != before or not chunks:
            return None
        return np.concatenate(chunks)
    return synthesise, ""


async def _run(args, settings) -> int:
    from app.local import tts_engine

    voices: dict[str, Synthesise] = {}
    for provider in dict.fromkeys(args.provider):      # every voice first: none is half checked
        synthesise, why_not = await (caramel_voice(settings) if provider == expression.CARAMEL
                                     else kokoro_voice())
        if synthesise is None:
            print(f"{provider}: cannot run here: {why_not}")
            return CANNOT_RUN
        voices[provider] = synthesise
    recognise, second = recogniser(settings)
    results: list[Result] = []
    for provider, synthesise in voices.items():
        started = time.monotonic()
        results += await check(provider, args.register, synthesise, recognise,
                               rate=tts_engine.PLAYBACK_RATE_HZ, step=args.step == "on",
                               table=args.table == "on", clips=args.clips, second=second)
        print(f"{provider}: done in {time.monotonic() - started:.0f} s")
    print(f"recognizer {settings.asr_model}; spoken-form step {args.step}; "
          f"pronunciation table {args.table}\n")
    status = report(results, show_all=args.all)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(as_json(results), indent=1, ensure_ascii=False) + "\n")
    if args.clips is not None:
        write_listening_list(results, args.clips)
    return status


def main(argv: list[str] | None = None) -> int:
    from app.local.config import Config

    parser = argparse.ArgumentParser(prog="python -m app.local.voice.fidelity",
                                     description=__doc__.split("\n\n")[0])
    parser.add_argument("--provider", action="append", required=True,
                        choices=(expression.KOKORO, expression.CARAMEL),
                        help="a voice to check; repeat for more than one")
    parser.add_argument("--register", action="append", choices=battery.REGISTERS,
                        help="a battery to run; repeat for more than one (default: all)")
    parser.add_argument("--step", choices=("on", "off"), default="on",
                        help="off: give the voice the text as written")
    parser.add_argument("--table", choices=("on", "off"), default="on",
                        help="off: skip the pronunciation table")
    parser.add_argument("--clips", type=Path, help="folder for the audio of clauses that differ")
    parser.add_argument("--json", type=Path, help="write every result to this file")
    parser.add_argument("--all", action="store_true", help="print every clause with a difference")
    args = parser.parse_args(argv)
    args.register = list(dict.fromkeys(args.register or battery.REGISTERS))
    return asyncio.run(_run(args, Config.from_env()))


if __name__ == "__main__":
    sys.exit(main())
