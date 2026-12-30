"""A script read aloud into sound files. An invented voice; no Kokoro."""
from __future__ import annotations

import io
import json
import sys
import tarfile
import wave

import numpy as np
import pytest

from app.local import tts_engine
from app.local.voice import read_aloud as ra

SECRET = "Mara keeps bees behind the mill."


def voice(given: list | None = None, *, wpm: float = 200.0):
    """Speaks at `wpm` words a minute at speed 1, with half a second of silence on both sides, as a real voice leaves some."""
    async def synthesise(text: str, speed: float):
        if given is not None:
            given.append((text, speed))
        quiet = np.zeros(ra.RATE // 2, np.float32)
        sound = np.full(int(len(text.split()) * 60 / wpm / speed * ra.RATE), 0.3, np.float32)
        swell = np.linspace(0.0, 1.0, 480, dtype=np.float32)
        sound[:480] *= swell
        sound[-480:] *= swell[::-1]
        return np.concatenate([quiet, sound, quiet])
    return synthesise


def test_numbers_versions_and_the_word_list_are_said_as_words():
    said = " ".join(text for text, _ in ra.pieces("In 0.13.0 evals pass at 95%. The p95 is fine.", {"evals": "ee-vals"}))
    assert "zero point thirteen point zero" in said and "ee-vals" in said and "ninety-five percent" in said and not any(c.isdigit() for c in said)
    assert "evalsheet" in ra.pieces("An evalsheet.", {"evals": "x", "eval": "y"})[0][0]


def test_a_step_is_cut_into_sentences_and_a_long_one_at_its_commas():
    long = ", ".join(["and one more thing to say here"] * 20) + "."
    out = ra.pieces(f"First. Second one!\n\nA new thought. {long}")
    assert [text for text, _ in out[:3]] == ["First.", "Second one!", "A new thought."]
    assert [gap for _, gap in out[:3]] == [ra.SENTENCE_GAP_S, ra.PARAGRAPH_GAP_S, ra.SENTENCE_GAP_S] and out[-1][1] == 0.0
    assert len(out) > 4 and all(len(text) <= ra.PIECE_CHARS for text, _ in out)


async def test_the_pieces_are_joined_without_their_own_silence_and_without_a_click():
    spoken = await ra.speak("One two three. Four five six.", voice(), 1.0)
    assert spoken.seconds == pytest.approx(2 * 0.9 + ra.SENTENCE_GAP_S, abs=0.05)
    assert np.abs(np.diff(spoken.pcm)).max() < 0.01 and spoken.pcm[0] == 0.0


async def test_a_piece_that_fails_once_is_asked_for_again():
    real, tries = voice(), []

    async def busy(text, speed):
        tries.append(text)
        return None if len(tries) == 1 else await real(text, speed)
    assert (await ra.speak("One two three.", busy, 1.0)).words == 3 and len(tries) == 2


async def test_all_steps_have_one_speed_that_comes_to_the_words_a_minute_asked_for():
    given: list = []
    steps = ["One two three four five six seven eight nine ten.", "Eleven more words come now and they are said just as fast."]
    spoken, speed = await ra.read(steps, voice(given), wpm=160)
    assert speed == pytest.approx(0.8, abs=0.03) and {s for _, s in given[1:]} == {speed}
    assert all(150 < s.words * 60 / s.seconds < 170 for s in spoken)
    assert (await ra.read(steps, voice(wpm=400), wpm=160))[1] == ra.SLOWEST


def run(monkeypatch, capsysbinary, raw: str, *args: str, synth=None, here: bool = True):
    make = synth or voice()

    async def kokoro(text, *, voice, speed):
        return await make(text, speed)
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    monkeypatch.setattr(tts_engine, "kokoro_available", lambda: here)
    monkeypatch.setattr(tts_engine, "synthesize_kokoro", kokoro)
    monkeypatch.setattr(ra.logging, "disable", lambda _level: None)
    code = ra.main(list(args))
    out, err = capsysbinary.readouterr()
    return code, out, err.decode()


def test_a_script_comes_back_as_sound_with_its_text_beside_it(monkeypatch, capsysbinary):
    code, out, err = run(monkeypatch, capsysbinary, json.dumps({"steps": [SECRET, "The end."]}))
    assert code == 0 and err == ""
    with tarfile.open(fileobj=io.BytesIO(out)) as tar:
        assert sorted(tar.getnames()) == ["step-01.txt", "step-01.wav", "step-02.txt", "step-02.wav", "steps.json"]
        assert tar.extractfile("step-01.txt").read().decode() == SECRET
        with wave.open(tar.extractfile("step-01.wav")) as w:
            assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (ra.RATE, 1, 2) and w.getnframes() > ra.RATE
        about = json.loads(tar.extractfile("steps.json").read())
    assert [s["file"] for s in about["steps"]] == ["step-01.wav", "step-02.wav"] and SECRET not in json.dumps(about)


async def _silent(_text, _speed):
    return None


async def _breaks(text, _speed):
    raise RuntimeError(text)


async def _slow(_text, _speed):
    import asyncio
    await asyncio.sleep(30)


@pytest.mark.parametrize(("raw", "args", "synth", "here", "code"), [
    ("no script", (), None, True, 2), ('{"steps": []}', (), None, True, 2), (json.dumps(["x" * (ra.MOST_CHARS + 1)]), (), None, True, 2),
    (json.dumps([SECRET]), (), None, False, 3), (json.dumps([SECRET]), (), _silent, True, 4), (json.dumps([SECRET]), (), _breaks, True, 4),
    (json.dumps([SECRET]), ("--limit", "0.05"), _slow, True, 5)])
def test_when_it_fails_there_is_a_code_one_line_and_no_sound_and_no_word_of_the_script(monkeypatch, capsysbinary, caplog, raw, args, synth, here, code):
    got, out, err = run(monkeypatch, capsysbinary, raw, *args, synth=synth, here=here)
    assert (got, out) == (code, b"") and err.startswith("read_aloud: ") and err.count("\n") == 1
    assert "Mara" not in err and "Mara" not in caplog.text
