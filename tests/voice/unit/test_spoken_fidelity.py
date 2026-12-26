"""X31 (VOX-SPK-009, server half): the text a voice is given has its numbers written out, and
nothing stored, shown or logged changes. Then the round-trip tool (app/local/voice/fidelity.py)
on a fake voice and a fake recognizer.

No model, no sound device, no network, no database. Kokoro's engine (tts_engine) is replaced by a
recorder; Caramel runs on the fake engine of test_caramel_talker. The battery clauses and their
gold spoken forms come from the pinned voxscribe-core wheel and are only read here.
"""
from __future__ import annotations

import json
import logging
import re
import wave
from functools import partial
from types import SimpleNamespace

import numpy as np
import pytest
from voxscribe.session.ports import ReplyStream
from voxscribe.session.stages.reply import speak_reply
from voxscribe.tts import fidelity as battery
from voxscribe.tts.spoken_form import spoken_form

from app.local import gate as gate_mod
from app.local import reply_chain, tts_engine
from app.local.voice import expression, fidelity, voice_provider
from app.local.voice.adapters import tts_caramel
from app.local.voice.adapters.tts_caramel import WARM_UP, CaramelTalker
from app.local.voice.adapters.tts_kokoro import KokoroTalker
from app.local.voice.barge_in import HeardReply
from app.local.voice.expression import CARAMEL, KOKORO, NATURAL, PLAIN, Pronunciation
from app.local.voice.host import SessionBinding, SessionScope, StreamClock

from .fakes import FakeAudioOut, FakeGate
from .test_caramel_talker import WEIGHTS, FakeEngine, Loader

RATE = tts_engine.PLAYBACK_RATE_HZ

# Five clauses from each register, chosen to cover dates, times, money, phone numbers, doses,
# percentages and plain sentences. Every clause of every register is also run once through
# every talker below; these are the ones the slower checks use.
SAMPLE = tuple(c for r in battery.REGISTERS for c in battery.battery(r)[:5])
ALL_CLAUSES = tuple(c for r in battery.REGISTERS for c in battery.battery(r))
WITH_DIGITS = tuple(c for c in ALL_CLAUSES if any(ch.isdigit() for ch in c.text))


# ── fakes ────────────────────────────────────────────────────────────────────


class KokoroEngine:
    """Stands in for tts_engine under KokoroTalker: records what each call was given."""

    def __init__(self, *, fail: str | None = None) -> None:
        self.fail = fail                         # a text whose synthesis raises
        self.calls: list[tuple[str, str]] = []

    def install(self, monkeypatch) -> KokoroEngine:
        for name in ("synthesize", "load_line", "load_phrase", "prerender_phrase"):
            monkeypatch.setattr(tts_engine, name, getattr(self, name))
        return self

    def _audio(self, kind: str, text: str) -> np.ndarray:
        self.calls.append((kind, text))
        if self.fail is not None and text == self.fail:
            raise RuntimeError("kokoro fault injected")
        return np.full(240, 0.05, dtype=np.float32)

    async def synthesize(self, text, *, voice=None, speed=1.0):
        return self._audio("synthesize", text)

    async def load_line(self, text, *, voice="", speed=1.0):
        return self._audio("line", text)

    async def load_phrase(self, text, *, voice=None):
        return self._audio("phrase", text)

    async def prerender_phrase(self, text, *, voice=None):
        return None

    def texts(self, kind: str | None = None) -> list[str]:
        return [t for k, t in self.calls if kind is None or k == kind]


def _settings(provider: str):
    return SimpleNamespace(voice_provider=provider, caramel_weights_dir=str(WEIGHTS),
                           caramel_voice="caramel-2-female", caramel_memory_limit_gb=4.0)


def _hook(natural: bool):
    """The host's hook as build_ports gives it, with the session's style fixed."""
    return lambda text, provider: expression.voice_text(text, provider, natural=natural)


@pytest.fixture
def talkers(monkeypatch):
    """Builds talkers through build_talker the way the host does, and closes them."""
    built: list = []
    engines: list[FakeEngine] = []
    voice_provider.reset()
    monkeypatch.setattr(tts_engine, "kokoro_available", lambda: True)

    async def build(case: str, *, voice_text=None, fake: FakeEngine | None = None):
        fake = fake or FakeEngine(chunks=2)
        engines.append(fake)
        if case == "kokoro":
            settings = _settings("kokoro")
        else:
            settings = _settings("caramel")
            monkeypatch.setattr(tts_caramel, "_check_weights", lambda folder: [])
            if case == "caramel_cannot_run":
                monkeypatch.setattr(voice_provider, "preflight", lambda s: "no Apple Silicon")
            else:
                monkeypatch.setattr(voice_provider, "preflight", lambda s: "")
                raises = ImportError("No module named 'mlx'") if case == "caramel_failed" else None
                monkeypatch.setattr(tts_caramel, "_load_caramel", Loader(fake, raises=raises))
        talker = voice_provider.build_talker(settings, get_voice_speed=None,
                                             voice_text=voice_text)
        built.append(talker)
        await talker.warm()
        return talker, fake

    yield build
    for e in engines:
        e.release.set()
    for t in built:
        if isinstance(t, CaramelTalker):
            t.close()
    voice_provider.reset()


async def _all(stream) -> list[np.ndarray]:
    return [chunk async for chunk in stream]


def _engine_texts(fake: FakeEngine) -> list[str]:
    from voxscribe.tts.spoken_form import spoken_form

    from app.local.voice.expression import THINKING
    # Exclude the two WARM_UP texts AND the first thinking line that warm() pre-renders into
    # the cache (via _prerender_first_thinking_line, called once from _load()).
    _warm_set = set(WARM_UP) | {spoken_form(next(iter(THINKING.values())))}
    return [t for t in fake.texts if t not in _warm_set]


# ── 1: what reaches the synthesis engine is the gold spoken form ─────────────

CASES = ("kokoro", "caramel", "caramel_failed", "caramel_cannot_run")


def _gold_for(clause, provider: str, natural: bool) -> str:
    """The gold spoken form with that provider's own entries applied: what its engine must get.
    For Kokoro it is the gold itself (test_x31_the_gold_is_what_kokoro_gets...)."""
    return expression.pronounce(clause.spoken, provider, register=natural)


@pytest.mark.parametrize("natural", [True, False], ids=["natural", "plain"])
@pytest.mark.parametrize("case", CASES)
async def test_x31_every_talker_gives_its_engine_the_gold_spoken_form(talkers, monkeypatch,
                                                                       case, natural):
    kokoro = KokoroEngine().install(monkeypatch)
    talker, fake = await talkers(case, voice_text=_hook(natural))
    expected_type = CaramelTalker if case in ("caramel", "caramel_failed") else KokoroTalker
    assert type(talker) is expected_type
    caramel_speaks = case == "caramel"
    assert (talker.status.active if isinstance(talker, CaramelTalker) else KOKORO) == \
        (CARAMEL if caramel_speaks else KOKORO)

    for clause in ALL_CLAUSES:
        for method in ("stream", "synthesize", "line", "fixed"):
            kokoro.calls.clear()
            fake.texts.clear()
            # Clear Caramel's line and fixed caches so each iteration exercises a fresh
            # synthesis call (the cache is a performance optimisation, not a fidelity
            # property; tested separately in test_one_voice.py).
            if hasattr(talker, "_line_cache"):
                talker._line_cache.clear()
                talker._fixed_cache.clear()
            if method == "stream":
                await _all(talker.stream(clause.text))
            else:
                await getattr(talker, method)(clause.text)
            on_caramel = caramel_speaks and method in ("stream", "synthesize", "line", "fixed")
            expected = _gold_for(clause, CARAMEL if on_caramel else KOKORO, natural)
            if method == "fixed":        # spoken_form only: no pronunciation table for cues
                expected = clause.spoken
            reached = _engine_texts(fake) + kokoro.texts()
            assert reached == [expected], (case, method, clause.id)
            assert bool(_engine_texts(fake)) == on_caramel, (case, method, clause.id)


@pytest.mark.parametrize("case", CASES)
async def test_x31_without_a_hook_numbers_are_still_written_out(talkers, monkeypatch, case):
    kokoro = KokoroEngine().install(monkeypatch)
    talker, fake = await talkers(case, voice_text=None)
    for clause in SAMPLE:
        kokoro.calls.clear()
        fake.texts.clear()
        await _all(talker.stream(clause.text))
        await talker.line(clause.text)
        first = _gold_for(clause, CARAMEL if case == "caramel" else KOKORO, False)
        # With Caramel active, line() also uses the Caramel engine (with Caramel gold).
        # With Kokoro, line() goes to Kokoro (spoken_form only: clause.spoken).
        line_gold = first if case == "caramel" else clause.spoken
        assert _engine_texts(fake) + kokoro.texts() == [first, line_gold], clause.id


async def test_x31_talkers_built_directly_write_numbers_out(monkeypatch):
    kokoro = KokoroEngine().install(monkeypatch)
    talker = KokoroTalker()
    clause = WITH_DIGITS[0]
    await talker.synthesize(clause.text)
    await talker.line(clause.text)
    await talker.fixed(clause.text)
    assert kokoro.texts() == [clause.spoken] * 3

    fake = FakeEngine(chunks=2)
    caramel = CaramelTalker(weights_dir=WEIGHTS, fallback=KokoroTalker(), voice="caramel-2-female",
                            memory_limit_gb=6.0, load_engine=Loader(fake),
                            check_weights=lambda folder: [])
    try:
        await caramel.warm()
        await _all(caramel.stream(clause.text))
        assert _engine_texts(fake) == [clause.spoken]
    finally:
        caramel.close()


def test_x31_the_battery_covers_all_five_registers_and_has_digits_in_each():
    assert set(battery.REGISTERS) == {"reference", "personal", "ideascribe", "senior_care",
                                      "classroom"}
    for register in battery.REGISTERS:
        assert any(any(ch.isdigit() for ch in c.text) for c in battery.battery(register))
    assert {c.id[:2] for c in SAMPLE} == {c.id[:2] for c in ALL_CLAUSES}


# ── 2: the stored and shown text is the approved text, byte for byte ─────────


class RecordingAudioOut(FakeAudioOut):
    """The speaker: records each SpokenClause's text (what the speaker and captions are given)."""

    def __init__(self) -> None:
        super().__init__()
        self.clause_texts: list[str] = []

    async def play_clause(self, clause, *, on_played=None) -> None:
        self.clause_texts.append(clause.text)
        await super().play_clause(clause, on_played=on_played)


async def _sentences(items):
    for s in items:
        yield s


async def _no_tools():
    return []


async def _speak(talker, sentences, *, gate=None):
    clock = StreamClock(mono=lambda: 0)
    captions: list[str] = []
    heard = HeardReply(clock, on_speaking=captions.append)
    out = RecordingAudioOut()
    outcome = await speak_reply(ReplyStream(sentences=heard.sentences(_sentences(sentences))),
                                gate=heard.gate(gate or FakeGate()), talker=talker,
                                audio_out=heard.audio_out(out), clock=clock, user_text="x",
                                session_tools=_no_tools)
    stored = (outcome.text, list(outcome.sentences), list(out.clause_texts),
              list(heard.released), list(heard.played_clauses), list(captions))
    return outcome, stored


@pytest.mark.parametrize("case", ["kokoro", "caramel"])
async def test_x31_speak_reply_stores_the_approved_text_and_the_engine_gets_the_spoken_form(
        talkers, monkeypatch, case):
    kokoro = KokoroEngine().install(monkeypatch)
    sentences = [c.text for c in SAMPLE]
    spoken = [c.spoken for c in SAMPLE]

    talker, fake = await talkers(case, voice_text=_hook(True))
    kokoro.calls.clear()
    fake.texts.clear()
    outcome, stored = await _speak(talker, sentences)
    reached = _engine_texts(fake) if case == "caramel" else kokoro.texts()
    assert reached == spoken
    assert outcome.text.encode() == " ".join(sentences).encode()
    assert [s.encode() for s in outcome.sentences] == [s.encode() for s in sentences]
    text, sents, clause_texts, released, played, captions = stored
    assert clause_texts == sentences and released == sentences and played == sentences
    assert captions[-1] == " ".join(sentences)
    assert not any(sp in " ".join(map(str, stored)) for sp in spoken if sp not in sentences)

    # The same run with an identity hook: the engine gets the written text, the record the same
    # bytes.
    plain_talker, plain_fake = await talkers(case, voice_text=lambda text, provider: text)
    kokoro.calls.clear()
    plain_fake.texts.clear()
    _, identity_stored = await _speak(plain_talker, sentences)
    reached = _engine_texts(plain_fake) if case == "caramel" else kokoro.texts()
    assert reached == sentences
    assert repr(identity_stored).encode() == repr(stored).encode()


async def test_x31_a_refused_reply_stores_the_gate_phrase_unchanged(talkers, monkeypatch):
    kokoro = KokoroEngine().install(monkeypatch)
    talker, _ = await talkers("kokoro", voice_text=_hook(False))
    clause = WITH_DIGITS[0]
    outcome, stored = await _speak(talker, [clause.text], gate=FakeGate(refuse=clause.text[:6]))
    assert outcome.text == "I can't help with that." and outcome.sentences == []
    assert kokoro.texts("phrase") == ["I can't help with that."]
    assert clause.spoken not in repr(stored)


def test_x31_the_phrases_warmed_at_start_are_the_keys_fixed_asks_for():
    """warm_phrase_cache renders each phrase as written and KokoroTalker.fixed looks it up as
    spoken_form makes it: they are the same cache key only while no warmed phrase has a digit."""
    phrases = (reply_chain._THINKING_PHRASE, gate_mod.DEFAULT_REFUSAL_PHRASE,
               gate_mod.CLASSROOM_REFUSAL_PHRASE, gate_mod.SENIORCARE_ESCALATION_PHRASE,
               gate_mod.ACTION_CLAIM_PHRASE)
    for phrase in phrases:
        assert spoken_form(phrase) == phrase


async def test_x31_a_conversation_stores_and_captions_the_written_numbers(monkeypatch):
    """The host's own reply path (reply_turn) with the shipped personal profile: what is
    recorded, returned and published as a caption keeps the digits; the voice gets words."""
    from .test_spoken_register import Conversation

    voiced: list[str] = []

    async def synthesize(text, **kw):
        voiced.append(text)
        return np.zeros(240, dtype=np.float32)

    monkeypatch.setattr(tts_engine, "synthesize", synthesize)
    clause = next(c for c in battery.battery("personal") if "$" in c.text or ":" in c.text)
    for style in (NATURAL, PLAIN):
        voiced.clear()
        events: list[tuple[str, dict]] = []
        written: list = []
        with Conversation(monkeypatch, style) as c:
            execute = c.pool.execute

            async def recording(sql, params=(), _execute=execute, _written=written):
                _written.append(tuple(params))
                return await _execute(sql, params)

            c.pool.execute = recording
            c.host._publish = lambda kind, data, _events=events: _events.append((kind, data))
            c.ports.talker = KokoroTalker(pronounce=partial(
                lambda text, provider: expression.voice_text(
                    text, provider, natural=c.session.expressiveness == NATURAL),
                provider=KOKORO))
            reply = await c.say("when is it", clause.text)
        assert reply == clause.text, style
        assert clause.spoken in voiced, style
        assert not any(clause.text in v for v in voiced), style
        stored = [p for params in written for p in params if isinstance(p, str)]
        assert clause.text in stored, style                  # the reply row, byte for byte
        assert not any(clause.spoken in p for p in stored), style
        captions = [d["text"] for k, d in events if k == "wake.reply" and d.get("text")]
        assert captions and all(clause.spoken not in t for t in captions), style
        assert any(clause.text in t for t in captions), style


# ── 3: plain and natural ─────────────────────────────────────────────────────


def _fidelity_entry(provider: str = KOKORO) -> Pronunciation:
    return Pronunciation(name="test-fidelity", pattern=re.compile(r"\bfortnight\b"),
                         replacement="two weeks", before="", after="",
                         providers=frozenset({provider}), fidelity=True)


@pytest.mark.parametrize("natural", [True, False])
def test_x31_numbers_are_written_out_in_plain_and_natural(natural):
    for clause in ALL_CLAUSES:
        for provider in (KOKORO, CARAMEL):
            given = expression.voice_text(clause.text, provider, natural=natural)
            assert given == _gold_for(clause, provider, natural), (provider, clause.id)
            assert not any(ch.isdigit() for ch in given), (provider, clause.id)


def _tre_measures() -> Pronunciation:
    (entry,) = [e for e in expression.PRONUNCIATIONS if e.name == "tre_measures"]
    return entry


@pytest.mark.parametrize("natural", [True, False], ids=["natural", "plain"])
def test_x31_the_gold_is_what_kokoro_gets_and_caramel_differs_only_by_the_measure_spelling(
        natural):
    tre = _tre_measures()
    differs = set()
    for clause in ALL_CLAUSES:
        assert expression.voice_text(clause.text, KOKORO, natural=natural) == clause.spoken, \
            clause.id
        caramel = expression.voice_text(clause.text, CARAMEL, natural=natural)
        assert caramel == tre.pattern.sub(tre.replacement, clause.spoken), clause.id
        if caramel != clause.spoken:
            differs.add(clause.id)
    # The battery holds at least one British measure spelling, and only those clauses differ.
    assert differs
    assert differs == {c.id for c in ALL_CLAUSES if tre.pattern.search(c.spoken)}


@pytest.mark.parametrize("natural", [True, False], ids=["natural", "plain"])
@pytest.mark.parametrize("written, us", [
    ("Walk 5 metres.", "Walk five meters."), ("One metre.", "One meter."),
    ("A litre of milk.", "A liter of milk."), ("Two litres.", "Two liters."),
    ("Ten kilometres away.", "Ten kilometers away."), ("Centimetre by centimetre.",
                                                       "Centimeter by centimeter."),
    ("5 millilitres.", "Five milliliters."), ("Metres and Litres.", "Meters and Liters."),
    ("Parameters, a diametre and the theatre.", "Parameters, a diametre and the theatre."),
])
def test_x31_caramel_gets_the_us_measure_spelling_in_both_styles(natural, written, us):
    assert expression.voice_text(written, CARAMEL, natural=natural) == us
    assert expression.voice_text(written, KOKORO, natural=natural) == spoken_form(written)


def test_x31_a_natural_entry_is_used_in_natural_only():
    text = "Mm-hmm, it is at 3 pm."
    assert expression.voice_text(text, KOKORO, natural=True) == "Um-hum, it is at three PM."
    assert expression.voice_text(text, KOKORO, natural=False) == "Mm-hmm, it is at three PM."
    for provider in (KOKORO, CARAMEL):
        assert expression.voice_text("Mm, at 3 pm.", provider, natural=True) == \
            "Hmm, at three PM."
        assert expression.voice_text("Mm, at 3 pm.", provider, natural=False) == \
            "Mm, at three PM."


@pytest.mark.parametrize("written", ["Mm-hmm, right.", "Mm hmm.", "Mm-hm.", "Mmm-hmm."])
def test_x31_caramel_is_not_given_a_half_rewritten_mm_hmm(written):
    # mm_hmm is Kokoro's only; for Caramel the agreeing hum should reach the voice as written.
    assert expression.voice_text(written, CARAMEL, natural=True) == written


def test_x31_the_measure_rewrite_keeps_the_case_of_the_word():
    assert expression.voice_text("TWO METRES and two Litres.", CARAMEL, natural=False) \
        == "TWO METERS and two Liters."


def test_x31_a_fidelity_entry_is_used_in_both_styles(monkeypatch):
    monkeypatch.setattr(expression, "PRONUNCIATIONS",
                        (*expression.PRONUNCIATIONS, _fidelity_entry()))
    text = "Mm-hmm, in a fortnight."
    assert expression.voice_text(text, KOKORO, natural=True) == "Um-hum, in a two weeks."
    assert expression.voice_text(text, KOKORO, natural=False) == "Mm-hmm, in a two weeks."


async def test_x31_the_host_hook_follows_the_sessions_style(monkeypatch):
    """build_ports' own hook, captured from its build_talker call with every model adapter
    replaced, applied inside a session of each style."""
    from app.local.voice import host, wake_setup
    from app.local.voice.adapters import (
        asr_whisper,
        audio_portaudio,
        delegate_ollama,
        gate_policy,
        store_postgres,
    )

    captured = {}

    class Recognizer:
        def __init__(self, *a, **kw):
            pass

        def warm(self):
            pass

    def build_talker(settings, *, get_voice_speed, voice_text):
        captured["voice_text"] = voice_text
        return KokoroTalker()

    monkeypatch.setattr(asr_whisper, "WhisperRecognizer", Recognizer)
    monkeypatch.setattr(audio_portaudio, "PortAudioIn", lambda engine: None)
    monkeypatch.setattr(audio_portaudio, "PortAudioOut", lambda engine: None)
    monkeypatch.setattr(wake_setup, "make_detector", lambda **kw: None)
    monkeypatch.setattr(delegate_ollama, "OllamaDelegate", lambda app: None)
    monkeypatch.setattr(gate_policy, "CorePolicyGate", lambda policy: None)
    monkeypatch.setattr(gate_policy, "session_policy", lambda app: None)
    monkeypatch.setattr(store_postgres, "PostgresSessionStore", lambda app: None)
    monkeypatch.setattr(voice_provider, "build_talker", build_talker)
    host.build_ports(SimpleNamespace(state=SimpleNamespace(settings=None, providers={})))
    hook = captured["voice_text"]

    text = "Mm-hmm, it is at 3 pm."
    assert hook(text, KOKORO) == "Mm-hmm, it is at three PM."       # no session: plain
    assert hook("Mm, 2 metres.", CARAMEL) == "Mm, two meters."
    scope = SessionScope()
    for style, said, caramel in ((NATURAL, "Um-hum, it is at three PM.", "Hmm, two meters."),
                                 (PLAIN, "Mm-hmm, it is at three PM.", "Mm, two meters.")):
        with scope.session(SessionBinding()) as session:
            session.expressiveness = style
            assert hook(text, KOKORO) == said, style
            assert hook(text, provider=KOKORO) == said, style
            assert hook("Mm, 2 metres.", CARAMEL) == caramel, style
            assert hook("Mm, 2 metres.", KOKORO) == caramel.replace("meters", "metres"), style


# ── 4: an entry applies only to the providers it names ───────────────────────


@pytest.mark.parametrize("named, other", [(KOKORO, CARAMEL), (CARAMEL, KOKORO)])
def test_x31_an_entry_applies_only_to_the_provider_it_names(monkeypatch, named, other):
    monkeypatch.setattr(expression, "PRONUNCIATIONS", (_fidelity_entry(named),))
    text = "Back in a fortnight, at 2 pm."
    for natural in (True, False):
        assert expression.voice_text(text, named, natural=natural) == \
            "Back in a two weeks, at two PM."
        assert expression.voice_text(text, other, natural=natural) == \
            "Back in a fortnight, at two PM."


def test_x31_each_shipped_entry_carries_the_measurement_for_the_voices_it_names():
    for entry in expression.PRONUNCIATIONS:
        assert entry.providers and entry.providers <= {KOKORO, CARAMEL}, entry.name
        if CARAMEL in entry.providers:
            assert entry.caramel, entry.name          # what the round trip heard
        if KOKORO in entry.providers:
            assert entry.before and entry.after, entry.name   # Kokoro's phonemes
    assert [e.name for e in expression.PRONUNCIATIONS if e.fidelity] == ["tre_measures"]
    assert len({e.name for e in expression.PRONUNCIATIONS}) == len(expression.PRONUNCIATIONS)


@pytest.mark.parametrize("text", ["It is 5 mm long.", "5 mm.", "Cut 10 mm, then 2 mm more.",
                                  "mm", "about mm"])
def test_x31_the_unit_mm_is_never_rewritten_by_any_provider(text):
    for provider in (KOKORO, CARAMEL):
        for register in (True, False):
            assert expression.pronounce(text, provider, register=register) == text
            given = expression.voice_text(text, provider, natural=register)
            assert "Hmm" not in given and "Um-hum" not in given


async def test_x31_each_talker_gets_its_own_providers_entries(talkers, monkeypatch):
    kokoro = KokoroEngine().install(monkeypatch)
    monkeypatch.setattr(expression, "PRONUNCIATIONS", (
        Pronunciation("k", re.compile(r"\bfortnight\b"), "KOKORO-WORD", "", "",
                      frozenset({KOKORO}), True),
        Pronunciation("c", re.compile(r"\bfortnight\b"), "CARAMEL-WORD", "", "",
                      frozenset({CARAMEL}), True)))
    talker, fake = await talkers("caramel", voice_text=_hook(False))
    kokoro.calls.clear()
    fake.texts.clear()
    await _all(talker.stream("In a fortnight, at 2 pm."))
    await talker.line("In a fortnight, at 2 pm.")
    # With Caramel active, both stream() and line() use the Caramel engine and its entries.
    assert _engine_texts(fake) == ["In a CARAMEL-WORD, at two PM.",
                                   "In a CARAMEL-WORD, at two PM."]
    assert kokoro.texts() == []


@pytest.mark.parametrize("style", ["other_name", "positional_only"])
async def test_x31_build_talker_hands_the_provider_by_position(talkers, monkeypatch, style):
    """The hook is called as hook(text, provider): its second parameter may have any name."""
    kokoro = KokoroEngine().install(monkeypatch)
    seen: list[str] = []
    if style == "other_name":
        def hook(text, voice_name):
            seen.append(voice_name)
            return expression.voice_text(text, voice_name, natural=False)
    else:
        def hook(text, voice_name, /):
            seen.append(voice_name)
            return expression.voice_text(text, voice_name, natural=False)
    talker, fake = await talkers("caramel", voice_text=hook)
    kokoro.calls.clear()
    fake.texts.clear()
    seen.clear()           # discard the warm-up pre-render call (_prerender_first_thinking_line)
    clause = WITH_DIGITS[0]
    await _all(talker.stream(clause.text))
    await talker.line(clause.text)
    # With Caramel active, both stream() and line() call the hook with CARAMEL.
    assert seen == [CARAMEL, CARAMEL]
    # Both Caramel engine calls receive the same spoken text; Kokoro is not involved.
    assert _engine_texts(fake) == [clause.spoken, clause.spoken] and kokoro.texts() == []


# ── 5: Caramel hands a clause to Kokoro: written out once, Kokoro's entries ──


_ENTRIES = (
    Pronunciation("k", re.compile(r"\bfortnight\b"), "KOKORO-WORD", "", "", frozenset({KOKORO}),
                  True),
    Pronunciation("c", re.compile(r"\bfortnight\b"), "CARAMEL-WORD", "", "",
                  frozenset({CARAMEL}), True),
    # Kokoro's entry for a word spoken_form writes: it shows the step ran before the table.
    Pronunciation("twice", re.compile(r"\btwo\b"), "TWO-AGAIN", "", "", frozenset({KOKORO}),
                  True),
)


@pytest.mark.parametrize("how", ["not_ready", "failed_before_audio"])
async def test_x31_a_clause_caramel_routes_to_kokoro_only_on_load_failure(
        talkers, monkeypatch, how):
    """When Caramel cannot load, the fallback Kokoro speaks with Kokoro's pronunciation entries.
    When Caramel fails at synthesis (failed_before_audio) the clause is dropped -- never Kokoro."""
    kokoro = KokoroEngine().install(monkeypatch)
    monkeypatch.setattr(expression, "PRONUNCIATIONS", _ENTRIES)
    calls: list[str] = []

    def hook(text, provider):
        calls.append(provider)
        return expression.voice_text(text, provider, natural=False)

    fake = FakeEngine(raise_at=0) if how == "failed_before_audio" else FakeEngine()
    case = "caramel_failed" if how == "not_ready" else "caramel"
    talker, fake = await talkers(case, voice_text=hook, fake=fake)
    kokoro.calls.clear()
    fake.texts.clear()
    calls.clear()

    text = "Back in a fortnight, at 2 pm."
    chunks = await _all(talker.stream(text))

    if how == "not_ready":
        # Load failure: Kokoro speaks it with Kokoro's pronunciation entries.
        assert sum(len(c) for c in chunks) > 0
        assert kokoro.texts() == ["Back in a KOKORO-WORD, at TWO-AGAIN PM."]
        assert calls == [KOKORO]
        assert _engine_texts(fake) == []
    else:
        # failed_before_audio: retried twice (same spoken text), then dropped.
        # _pronounce is called once before the retry loop, so the hook fires once.
        assert chunks == []
        assert kokoro.texts() == []
        assert _engine_texts(fake) == ["Back in a CARAMEL-WORD, at two PM.",
                                       "Back in a CARAMEL-WORD, at two PM."]
        assert calls == [CARAMEL]   # hook fires once; retry reuses the same spoken text


async def test_x31_synthesize_after_a_cut_off_writes_the_clause_once_and_kokoro_is_not_asked(
        talkers, monkeypatch):
    kokoro = KokoroEngine().install(monkeypatch)
    talker, fake = await talkers("caramel", voice_text=_hook(False),
                                 fake=FakeEngine(raise_at=1))
    clause = WITH_DIGITS[0]
    kokoro.calls.clear()
    fake.texts.clear()
    pcm = await talker.synthesize(clause.text)
    assert _engine_texts(fake) == [clause.spoken]
    # One voice (owner decision 2026-12-26): the cut-off line is not said by anyone else.
    assert kokoro.texts() == [] and len(pcm) == 0


# ── 6: no log record from the speech path holds clause text ──────────────────


def _windows(text: str, size: int = 3) -> set[str]:
    words = text.split()
    return {" ".join(words[i:i + size]) for i in range(max(1, len(words) - size + 1))}


async def test_x31_no_log_record_holds_clause_text(talkers, monkeypatch, caplog):
    failing, passing, cut_off = WITH_DIGITS[0], WITH_DIGITS[1], WITH_DIGITS[2]
    caplog.set_level(logging.DEBUG)

    # Kokoro's own engine module, its model replaced: one clause raises, the system voice
    # behind it fails too; another succeeds.
    def synth(kokoro, text, voice, speed=1.0):
        if text == failing.spoken:
            raise RuntimeError("model fault")
        return np.full(240, 0.05, dtype=np.float32), RATE

    async def get_kokoro():
        return object()

    def say_to_wav(text, path, *, voice):
        raise RuntimeError("say fault")

    monkeypatch.setattr(tts_engine, "_get_kokoro", get_kokoro)
    monkeypatch.setattr(tts_engine, "_kokoro_synth_sync", synth)
    monkeypatch.setattr(tts_engine, "_say_to_wav", say_to_wav)
    monkeypatch.setattr(tts_engine, "prerender_phrase", KokoroEngine().prerender_phrase)
    kokoro = KokoroTalker(pronounce=partial(_hook(True), provider=KOKORO))
    assert len(await kokoro.synthesize(failing.text)) == 0
    assert len(await kokoro.synthesize(passing.text)) > 0

    # Caramel: a clause that fails before audio (Kokoro speaks it), one cut off after audio,
    # one that plays; and the reply stage over all of them.
    talker, fake = await talkers("caramel", voice_text=_hook(True), fake=FakeEngine(chunks=3))
    talker._fallback = kokoro
    await _all(talker.stream(passing.text))
    fake.raise_at = 0
    await _all(talker.stream(failing.text))
    fake.raise_at = 1
    await _speak(talker, [cut_off.text, passing.text, failing.text])

    assert caplog.records
    for record in caplog.records:
        message = record.getMessage() + (logging.Formatter().formatException(record.exc_info)
                                         if record.exc_info else "")
        for clause in (failing, passing, cut_off):
            for form in (clause.text, clause.spoken):
                for window in _windows(form):
                    assert window not in message, (record.name, clause.id)


# ── 7: one name per provider ─────────────────────────────────────────────────


def test_x31_provider_names_are_the_voice_providers():
    assert expression.KOKORO == voice_provider.KOKORO
    assert expression.CARAMEL == voice_provider.CARAMEL


# ── 8: the round-trip tool on a fake voice and a fake recognizer ─────────────

REGISTER = "senior_care"


class Voice:
    """A fake voice: the audio is a marker for the text it was given; returns None for the
    clauses in `silent`."""

    def __init__(self, *, silent: tuple[str, ...] = ()) -> None:
        self.given: list[str] = []
        self.silent = silent

    async def __call__(self, text: str):
        self.given.append(text)
        if text in self.silent:
            return None
        return np.full(RATE // 2, 0.1, dtype=np.float32)


def _recognizer(voice: Voice, change=lambda text: text):
    """Hears the last text the voice was given, through `change`."""
    def recognise(pcm, rate):
        assert rate == RATE and len(pcm)
        return change(voice.given[-1])
    return recognise


async def _check(voice, recognise, **kw):
    return await fidelity.check("kokoro", [REGISTER], voice, recognise, rate=RATE, **kw)


async def test_x31_tool_a_changed_number_is_critical():
    first = battery.battery(REGISTER)[0]
    voice = Voice()
    target = first.spoken.split()[2]                 # a number word in the first clause
    assert battery.is_critical(target.strip(",."))

    def change(text):
        return text.replace(target, "eleven", 1) if text == first.spoken else text

    results = await _check(voice, _recognizer(voice, change))
    critical = [r for r in results if r.critical]
    assert [r.clause.id for r in critical] == [first.id]
    assert fidelity.report(results, echo=lambda line: None) == fidelity.CRITICAL


async def test_x31_tool_digits_for_the_same_words_are_not_a_difference():
    voice = Voice()
    written = {c.spoken: c.text for c in battery.battery(REGISTER)}
    results = await _check(voice, _recognizer(voice, written.__getitem__))
    assert len(results) == len(battery.battery(REGISTER))
    assert all(r.spoken and not r.critical for r in results)
    assert all(r.score.differences == () for r in results)
    lines: list[str] = []
    assert fidelity.report(results, echo=lines.append) == fidelity.OK
    assert not any("CRITICAL" in line for line in lines)


async def test_x31_tool_a_voice_that_says_nothing_is_not_spoken_and_fails_the_run():
    clause = battery.battery(REGISTER)[3]
    voice = Voice(silent=(clause.spoken,))
    results = await _check(voice, _recognizer(voice))
    silent = [r for r in results if not r.spoken]
    assert [r.clause.id for r in silent] == [clause.id] and not silent[0].critical
    lines: list[str] = []
    assert fidelity.report(results, echo=lines.append) == fidelity.CRITICAL
    assert any(clause.id in line and "not spoken" in line for line in lines)
    row = [r for r in fidelity.as_json(results) if r["id"] == clause.id][0]
    assert row["spoken_by_this_voice"] is False and row["words"] == 0


async def test_x31_tool_clips_are_written_only_for_clauses_that_differ(tmp_path):
    clauses = battery.battery(REGISTER)
    changed, added = clauses[1], clauses[6]
    voice = Voice()

    def change(text):
        if text == changed.spoken:
            return text.replace("ten", "two", 1)
        if text == added.spoken:
            return "Okay. " + text                   # a word added, not critical
        return text

    clips = tmp_path / "clips"
    results = await _check(voice, _recognizer(voice, change), clips=clips)
    written = sorted(p.name for p in (clips / "kokoro").iterdir())
    assert written == sorted([f"{changed.id}.wav", f"{added.id}.wav"])
    with wave.open(str(clips / "kokoro" / f"{changed.id}.wav")) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getnframes() == RATE // 2
    fidelity.write_listening_list(results, clips)
    listing = (clips / "listen.txt").read_text()
    assert f"kokoro/{changed.id}.wav  CRITICAL" in listing
    assert f"kokoro/{added.id}.wav\n" in listing
    assert listing.count(".wav") == 2


@pytest.mark.parametrize("step, table", [(False, True), (True, False), (True, True)])
async def test_x31_tool_step_and_table_decide_what_the_voice_is_given(monkeypatch, step, table):
    monkeypatch.setattr(expression, "PRONUNCIATIONS", (
        Pronunciation("t", re.compile(r"\bthe\b"), "THE", "", "", frozenset({KOKORO}), True),))
    voice = Voice()
    results = await _check(voice, _recognizer(voice), step=step, table=table)
    clauses = battery.battery(REGISTER)
    if not step:
        expected = [c.text for c in clauses]
    elif not table:
        expected = [spoken_form(c.text) for c in clauses]
    else:
        expected = [re.sub(r"\bthe\b", "THE", c.spoken) for c in clauses]
    assert voice.given == expected
    assert [r.given for r in results] == expected
    # The score is always against the gold spoken form, never against what the voice was given.
    if not step:
        assert all(r.score.words == len(battery.comparison_words(c.spoken))
                   for r, c in zip(results, clauses, strict=True))


async def test_x31_tool_scores_against_the_gold_form_not_against_what_the_voice_was_given(
        monkeypatch):
    """A voice given a respelling and heard saying it differs from the gold form: the check
    must not take the text the voice was given as the reference."""
    monkeypatch.setattr(expression, "PRONUNCIATIONS", (
        Pronunciation("t", re.compile(r"\btablet\b"), "tabby", "", "", frozenset({KOKORO}),
                      True),))
    voice = Voice()
    results = await _check(voice, _recognizer(voice))
    respelled = [r for r in results if "tabby" in r.given]
    assert respelled
    for r in respelled:
        assert r.critical
        assert {(d.expected, d.heard) for d in r.score.differences} == {("tablet", "tabby")}


def test_x31_tool_the_style_follows_the_registers_product():
    text = "Mm-hmm, at 3 pm."
    assert fidelity.to_voice(KOKORO, "personal")(text) == "Um-hum, at three PM."
    assert fidelity.to_voice(KOKORO, "senior_care")(text) == "Mm-hmm, at three PM."
    assert fidelity.to_voice(KOKORO, "personal", step=False)(text) == text


async def test_x31_tool_json_carries_what_the_listening_list_needs():
    first = battery.battery(REGISTER)[0]
    voice = Voice()
    target = first.spoken.split()[2]
    results = await _check(voice, _recognizer(
        voice, lambda t: t.replace(target, "eleven", 1) if t == first.spoken else t))
    rows = fidelity.as_json(results)
    json.dumps(rows)
    row = rows[0]
    assert set(row) == {"provider", "register", "id", "written", "spoken", "given", "heard",
                        "spoken_by_this_voice", "seconds", "words", "critical", "garbled",
                        "heard_again", "critical_again", "differences"}
    assert row["heard_again"] == "" and row["critical_again"] is None     # no second hearing
    assert row["critical"] is True and row["garbled"] is False
    assert all(r["critical"] is False and r["garbled"] is False for r in rows[1:])
    assert (row["provider"], row["register"], row["id"]) == ("kokoro", REGISTER, first.id)
    assert row["written"] == first.text and row["spoken"] == first.spoken
    assert row["given"] == first.spoken and "eleven" in row["heard"]
    assert row["spoken_by_this_voice"] is True and row["seconds"] == 0.5
    assert row["differences"] == [{"kind": "changed", "expected": target.strip(",."),
                                   "heard": "eleven", "critical": True, "leading": False}]
    assert all(r["differences"] == [] for r in rows[1:])


async def test_x31_tool_a_second_hearing_is_shown_and_never_clears_a_clause(tmp_path):
    first = battery.battery(REGISTER)[0]
    voice = Voice()
    target = first.spoken.split()[2]
    asked: list[str] = []

    def second(pcm, rate):
        asked.append(voice.given[-1])
        return voice.given[-1]                       # this hearing has every word right

    results = await _check(voice, _recognizer(
        voice, lambda t: t.replace(target, "eleven", 1) if t == first.spoken else t),
        second=second, clips=tmp_path)
    assert asked == [first.spoken]                   # only the critical clause is heard again
    flagged = results[0]
    assert flagged.critical and flagged.second == first.spoken
    assert flagged.second_agrees is False
    assert all(r.second == "" and r.second_agrees is None for r in results[1:])

    lines: list[str] = []
    assert fidelity.report(results, echo=lines.append) == fidelity.CRITICAL
    assert any(line.startswith("  again  :") and "not critical in this hearing" in line
               for line in lines)
    row = fidelity.as_json(results)[0]
    assert row["heard_again"] == first.spoken and row["critical_again"] is False
    fidelity.write_listening_list(results, tmp_path)
    assert f"  again: {first.spoken}" in (tmp_path / "listen.txt").read_text()


async def test_x31_tool_a_second_hearing_that_agrees_is_counted_in_both():
    first = battery.battery(REGISTER)[0]
    voice = Voice()
    target = first.spoken.split()[2]

    def wrong(text):
        return text.replace(target, "eleven", 1) if text == first.spoken else text

    results = await _check(voice, _recognizer(voice, wrong), second=_recognizer(voice, wrong))
    assert results[0].second_agrees is True
    lines: list[str] = []
    fidelity.report(results, echo=lines.append)
    header = lines[0]
    assert "critical clauses" in header and "in both hearings" in header
    total = next(line for line in lines if line.startswith("kokoro") and " all " in line)
    assert total.split()[5:7] == ["1", "1"]          # critical, and critical in both hearings


async def test_x31_tool_report_returns_zero_on_a_clean_run():
    voice = Voice()
    results = await fidelity.check("caramel", battery.REGISTERS, voice, _recognizer(voice),
                                   rate=RATE)
    assert len(results) == len(ALL_CLAUSES)
    lines: list[str] = []
    assert fidelity.report(results, echo=lines.append, show_all=True) == fidelity.OK
    assert sum(line.startswith("caramel") for line in lines) == len(battery.REGISTERS) + 1


# ── 8: the tool's command line, with no model loaded ─────────────────────────


SETTINGS = SimpleNamespace(asr_model="fake-recognizer")


@pytest.fixture
def no_config(monkeypatch):
    from app.local import config

    monkeypatch.setattr(config.Config, "from_env", classmethod(lambda cls: SETTINGS))


def _capture_run(monkeypatch):
    seen = {}

    async def run(args, settings):
        seen.update(args=args, settings=settings)
        return 7

    monkeypatch.setattr(fidelity, "_run", run)
    return seen


def test_x31_tool_main_defaults(monkeypatch, no_config):
    seen = _capture_run(monkeypatch)
    assert fidelity.main(["--provider", "kokoro"]) == 7
    args = seen["args"]
    assert args.provider == ["kokoro"] and args.register == list(battery.REGISTERS)
    assert (args.step, args.table, args.clips, args.json, args.all) == ("on", "on", None, None,
                                                                        False)
    assert seen["settings"] is SETTINGS


def test_x31_tool_main_options(monkeypatch, no_config, tmp_path):
    seen = _capture_run(monkeypatch)
    fidelity.main(["--provider", "caramel", "--provider", "kokoro", "--register", "classroom",
                   "--register", "classroom", "--register", "personal", "--step", "off",
                   "--table", "off", "--clips", str(tmp_path), "--json", str(tmp_path / "r.json"),
                   "--all"])
    args = seen["args"]
    assert args.provider == ["caramel", "kokoro"]
    assert args.register == ["classroom", "personal"]
    assert (args.step, args.table, args.all) == ("off", "off", True)
    assert args.clips == tmp_path and args.json == tmp_path / "r.json"


@pytest.mark.parametrize("argv", [[], ["--provider", "say"], ["--provider", "kokoro",
                                                               "--register", "nope"],
                                  ["--provider", "kokoro", "--step", "maybe"]])
def test_x31_tool_main_refuses_bad_arguments(monkeypatch, no_config, argv, capsys):
    _capture_run(monkeypatch)
    with pytest.raises(SystemExit) as stop:
        fidelity.main(argv)
    assert stop.value.code == 2


def _loaders(monkeypatch, voice: Voice, *, caramel_why: str = "", change=lambda t: t):
    loaded: list[str] = []

    def recogniser(settings):
        loaded.append("recognizer")
        return _recognizer(voice, change), _recognizer(voice)      # the second hears it right

    async def kokoro_voice():
        loaded.append("kokoro")
        return voice, ""

    async def caramel_voice(settings):
        loaded.append("caramel")
        return (None, caramel_why) if caramel_why else (voice, "")

    monkeypatch.setattr(fidelity, "recogniser", recogniser)
    monkeypatch.setattr(fidelity, "kokoro_voice", kokoro_voice)
    monkeypatch.setattr(fidelity, "caramel_voice", caramel_voice)
    return loaded


def test_x31_tool_main_runs_with_the_loaders_replaced(monkeypatch, no_config, tmp_path,
                                                      capsys):
    voice = Voice()
    first = battery.battery(REGISTER)[0]
    loaded = _loaders(monkeypatch, voice,
                      change=lambda t: t.replace("seven", "eleven", 1) if t == first.spoken else t)
    out = tmp_path / "out" / "results.json"
    status = fidelity.main(["--provider", "kokoro", "--provider", "kokoro", "--register",
                            REGISTER, "--json", str(out), "--clips", str(tmp_path / "clips")])
    assert status == fidelity.CRITICAL
    assert loaded == ["kokoro", "recognizer"]          # every voice is built before any check
    rows = json.loads(out.read_text())
    assert len(rows) == len(battery.battery(REGISTER))
    assert (tmp_path / "clips" / "listen.txt").read_text().startswith(f"kokoro/{first.id}.wav")
    assert f"kokoro {first.id} CRITICAL" in capsys.readouterr().out


def test_x31_tool_main_says_when_a_voice_cannot_run(monkeypatch, no_config, capsys):
    loaded = _loaders(monkeypatch, Voice(), caramel_why="no Apple Silicon")
    status = fidelity.main(["--provider", "caramel", "--register", REGISTER])
    assert status == fidelity.CANNOT_RUN
    assert loaded == ["caramel"]                       # no recognizer loaded for nothing
    assert "caramel: cannot run here: no Apple Silicon" in capsys.readouterr().out


def test_x31_tool_a_voice_that_cannot_run_stops_the_run_before_any_clause(monkeypatch,
                                                                          no_config, tmp_path,
                                                                          capsys):
    voice = Voice()
    loaded = _loaders(monkeypatch, voice, caramel_why="no Apple Silicon")
    out = tmp_path / "results.json"
    status = fidelity.main(["--provider", "kokoro", "--provider", "caramel", "--json", str(out),
                            "--clips", str(tmp_path / "clips")])
    assert status == fidelity.CANNOT_RUN
    assert loaded == ["kokoro", "caramel"]
    assert voice.given == []                           # Kokoro was built, never checked
    assert not out.exists() and not (tmp_path / "clips").exists()
    printed = capsys.readouterr().out
    assert "caramel: cannot run here" in printed and "done in" not in printed


def test_x31_tool_main_clean_run_is_zero(monkeypatch, no_config):
    _loaders(monkeypatch, Voice())
    assert fidelity.main(["--provider", "kokoro", "--provider", "caramel"]) == fidelity.OK


# ── 8: a clause not heard back is critical, whatever its words ───────────────


def _result(spoken: str, heard: str) -> fidelity.Result:
    clause = battery.Clause(id="t-01", text=spoken, spoken=spoken)
    return fidelity.Result("kokoro", "reference", clause, spoken, heard,
                           battery.score(spoken, heard), 1.0)


def _quiet_for(ids: tuple[str, ...], heard: str):
    """A recognizer that hears `heard` for the clauses in `ids`, the gold for the rest."""
    by_spoken = {c.spoken: c.id for c in battery.battery("reference")}
    voice = Voice()

    def recognise(pcm, rate):
        return heard if by_spoken[voice.given[-1]] in ids else voice.given[-1]
    return voice, recognise


@pytest.mark.parametrize("ids, heard", [(("rf-01", "rf-02"), ""), (("rf-01",), ""),
                                        (("rf-01",), "Banana telescope.")])
async def test_x31_tool_a_clause_not_heard_back_fails_the_run(ids, heard):
    voice, recognise = _quiet_for(ids, heard)
    results = await fidelity.check("kokoro", ["reference"], voice, recognise, rate=RATE)
    for r in results:
        if r.clause.id in ids:
            # No critical word in these clauses: only the share not heard makes them critical.
            assert r.score.ok and r.garbled and r.critical, r.clause.id
        else:
            assert not r.critical, r.clause.id
    lines: list[str] = []
    assert fidelity.report(results, echo=lines.append) == fidelity.CRITICAL
    assert lines.count("  half or more of the clause was not heard back") == len(ids)
    rows = {row["id"]: row for row in fidelity.as_json(results)}
    assert all(rows[i]["garbled"] is True and rows[i]["critical"] is True for i in ids)


def test_x31_tool_an_added_word_is_not_a_clause_not_heard_back():
    sure = [c for c in battery.battery("reference") if c.id == "rf-01"][0]
    r = _result(sure.spoken, "Uh, sure.")
    assert r.score.differences and not r.garbled and not r.critical


def test_x31_tool_half_a_clause_changed_is_not_heard_back():
    spoken = "Please close the door."
    assert _result(spoken, "Please close the window.").garbled is False
    assert _result(spoken, "Please open the window.").garbled is True
    assert _result(spoken, "Please open the window.").critical is True
    assert _result(spoken, "Please.").garbled is True          # three of four dropped
    assert _result(spoken, "Please close the door.").garbled is False
    assert fidelity.MISSED_SHARE == 0.5


def test_x31_tool_a_clause_not_spoken_is_not_called_garbled():
    clause = battery.battery("reference")[0]
    r = fidelity.Result("kokoro", "reference", clause, clause.spoken, "", None, 0.0)
    assert not r.garbled and not r.critical and not r.spoken


@pytest.mark.parametrize("char, numeral", [("5", True), ("\u00be", True), ("\u00b2", True),
                                           ("\u2162", True), ("$", True), ("%", True),
                                           ("\u00a3", True), ("\u20ac", True), ("\u00a2", True),
                                           ("\u0663", True), ("a", False), (".", False),
                                           (" ", False), ("-", False)])
def test_x31_tool_the_recognizer_suppresses_every_numeral(char, numeral):
    assert fidelity._numeral(char) is numeral


def test_x31_tool_recogniser_on_a_fake_model(monkeypatch):
    """recogniser() with faster_whisper's model and tokenizer replaced: the tokens it
    suppresses, and the audio it hands the model (16 kHz float32)."""
    import faster_whisper
    import faster_whisper.tokenizer

    vocabulary = ["hello", " 5", "\u00be", "$", " world", "\u2162", "a.", "%"]
    built, calls = {}, []

    class Model:
        hf_tokenizer = object()
        model = SimpleNamespace(is_multilingual=False)

        def __init__(self, name, *, device, compute_type):
            built.update(name=name, device=device, compute_type=compute_type)

        def transcribe(self, audio, **kw):
            calls.append((audio, kw))
            return iter([SimpleNamespace(text=" ten milligrams "),
                         SimpleNamespace(text="at seven PM. ")]), None

    class Tokenizer:
        def __init__(self, hf, multilingual, *, task, language):
            assert task == "transcribe" and language == "en"
            self.eot = len(vocabulary)

        def decode(self, ids):
            return "".join(vocabulary[i] for i in ids)

    monkeypatch.setattr(faster_whisper, "WhisperModel", Model)
    monkeypatch.setattr(faster_whisper.tokenizer, "Tokenizer", Tokenizer)
    settings = SimpleNamespace(asr_model="small.en", asr_device="cpu", asr_compute_type="int8",
                               asr_language="en")
    recognise, with_digits = fidelity.recogniser(settings)
    assert built == {"name": "small.en", "device": "cpu", "compute_type": "int8"}

    heard = recognise(np.full(RATE, 0.1, dtype=np.float32), RATE)
    assert heard == "ten milligrams at seven PM."
    ((audio, kw),) = calls
    assert audio.dtype == np.float32 and audio.ndim == 1 and len(audio) == 16_000
    assert kw["language"] == "en" and kw["beam_size"] == fidelity.BEAM_SIZE
    assert kw["suppress_tokens"] == [-1, 1, 2, 3, 5, 7]

    # The second hearing is the same model with digits allowed.
    assert with_digits(np.full(RATE, 0.1, dtype=np.float32), RATE) == heard
    (_, (audio, kw)) = calls
    assert len(audio) == 16_000 and kw["suppress_tokens"] == [-1]


# ── 8: the tool's real voices never score another voice as the one under test ─


async def test_x31_tool_kokoro_voice_does_not_score_the_system_voice(monkeypatch):
    """When Kokoro fails, tts_engine.synthesize speaks with the system voice; the tool must
    report that clause as not spoken, not score the system voice as Kokoro."""
    said: list[str] = []

    async def kokoro_fails(text, voice, speed=1.0):
        return None

    def say_to_wav(text, path, *, voice):
        said.append(text)

    monkeypatch.setattr(tts_engine, "kokoro_available", lambda: True)
    monkeypatch.setattr(tts_engine, "_kokoro_synthesize", kokoro_fails)
    monkeypatch.setattr(tts_engine, "_say_to_wav", say_to_wav)
    monkeypatch.setattr(tts_engine, "_read_wav_float32",
                        lambda path, np_: np.full(RATE, 0.1, dtype=np.float32))
    synthesise, why = await fidelity.kokoro_voice()
    assert why == ""
    assert await synthesise("Hello there.") is None
    assert said == []


async def test_x31_synthesize_kokoro_never_speaks_with_the_system_voice(monkeypatch):
    said: list[str] = []
    kokoro_ok = [False]

    async def kokoro(text, voice, speed=1.0):
        return np.full(RATE, 0.1, dtype=np.float32) if kokoro_ok[0] else None

    monkeypatch.setattr(tts_engine, "_kokoro_synthesize", kokoro)
    monkeypatch.setattr(tts_engine, "_say_to_wav", lambda text, path, *, voice: said.append(text))
    monkeypatch.setattr(tts_engine, "_read_wav_float32",
                        lambda path, np_: np.full(RATE, 0.1, dtype=np.float32))
    assert await tts_engine.synthesize_kokoro("Hello.") is None
    assert said == []
    kokoro_ok[0] = True
    assert len(await tts_engine.synthesize_kokoro("Hello.", voice="af_heart", speed=1.2)) == RATE
    # The engine's own synthesize still falls back, so the tool must not use it.
    kokoro_ok[0] = False
    assert await tts_engine.synthesize("Hello.") is not None and said == ["Hello."]


async def test_x31_tool_kokoro_voice_returns_kokoros_audio(monkeypatch):
    async def kokoro_speaks(text, voice, speed=1.0):
        return np.full(RATE, 0.1, dtype=np.float32)

    monkeypatch.setattr(tts_engine, "kokoro_available", lambda: True)
    monkeypatch.setattr(tts_engine, "_kokoro_synthesize", kokoro_speaks)
    synthesise, _ = await fidelity.kokoro_voice()
    assert len(await synthesise("Hello there.")) == RATE


async def test_x31_tool_kokoro_voice_cannot_run_without_its_files(monkeypatch):
    monkeypatch.setattr(tts_engine, "kokoro_available", lambda: False)
    synthesise, why = await fidelity.kokoro_voice()
    assert synthesise is None and "Kokoro" in why


@pytest.fixture
def caramel_tool(monkeypatch):
    made: list[CaramelTalker] = []
    real = tts_caramel.CaramelTalker

    def track(*a, **kw):
        talker = real(*a, **kw)
        made.append(talker)
        return talker

    monkeypatch.setattr(tts_caramel, "CaramelTalker", track)
    monkeypatch.setattr(voice_provider, "preflight", lambda s: "")
    monkeypatch.setattr(tts_caramel, "_check_weights", lambda folder: [])

    async def build(fake: FakeEngine | None = None, *, raises=None):
        fake = fake or FakeEngine(chunks=2)
        monkeypatch.setattr(tts_caramel, "_load_caramel", Loader(fake, raises=raises))
        synthesise, why = await fidelity.caramel_voice(_settings("caramel"))
        return synthesise, why, fake

    yield build
    for t in made:
        t.close()


async def test_x31_tool_caramel_voice_gives_the_engine_exactly_what_check_made(caramel_tool):
    synthesise, why, fake = await caramel_tool()
    assert why == ""
    pcm = await synthesise("ten milligrams at 7 pm")
    assert len(pcm) > 0
    assert _engine_texts(fake) == ["ten milligrams at 7 pm"]     # no second spoken-form step


async def test_x31_tool_caramel_voice_reports_a_clause_kokoro_would_have_said(caramel_tool):
    synthesise, _, fake = await caramel_tool(FakeEngine(raise_at=0))
    assert await synthesise("Hello there.") is None


async def test_x31_tool_caramel_voice_reports_a_clause_cut_off_as_not_spoken(caramel_tool):
    synthesise, _, fake = await caramel_tool(FakeEngine(raise_at=1))
    assert await synthesise("Hello there.") is None


async def test_x31_tool_caramel_voice_that_does_not_load_cannot_run(caramel_tool):
    synthesise, why, _ = await caramel_tool(raises=ImportError("No module named 'mlx'"))
    assert synthesise is None and "ImportError" in why
