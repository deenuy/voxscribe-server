"""A conversation on the client: heard here, answered by the engine, spoken in one voice.

The host, the ports for replies, gate and sessions, and the link are the real ones; the engine
is the fake one that follows the contract; microphone, recognizer and voice are fakes."""
from __future__ import annotations

import asyncio
import logging

import numpy as np
import pytest
from voxscribe.session.ports import GATE_PASS, GATE_REFUSE

from app.local.voice import host as base
from app.local.voice.host import (
    CHIME_ACK,
    CHIME_ERR,
    CHUNK_FRAMES,
    SAMPLE_RATE,
    VoiceConfig,
    WakeState,
)
from app.local.voice_client import host as client_host_mod
from app.local.voice_client.host import ClientHost, ClientScope, without_phrase_tail
from app.local.voice_client.link import EngineLink
from app.local.voice_client.ports import (
    LOST_LINE,
    UNAVAILABLE_LINE,
    EngineDelegate,
    EngineGate,
    SessionLedger,
    Volume,
    _NoOtherVoice,
    build_voice,
)
from tests.voice.unit.fakes import (
    Burst,
    EndlessQueue,
    FakeAudioIn,
    FakeRecognizer,
    chunk,
    fake_ports,
    policy_gate,
    sim_ports,
)

from .fake_engine import FakeEngine, done, says, sentence


def client_host(engine: FakeEngine, heard, *, make=fake_ports, config=None, **over):
    link = EngineLink(engine.address)
    delegate = EngineDelegate(link)
    made = make(recognizer=FakeRecognizer(heard), delegate=delegate, gate=EngineGate(delegate),
                store=SessionLedger(delegate, link), **over)
    ports, capture = made if isinstance(made, tuple) else (made, EndlessQueue())
    ports.talker = Volume(ports.talker)
    events: list = []
    host = ClientHost(config or VoiceConfig(max_turns=len(heard)), ports,
                      publish=lambda kind, data: events.append((kind, data)))
    return host, ports, capture, events


async def converse(host, capture):
    await asyncio.wait_for(host.run_session(capture, score=0.9, detector="fake"), 20)


def spoken(ports) -> list[str]:
    return ports.talker.synthesized + ports.talker.fixed_phrases


async def test_the_engines_sentences_are_spoken_in_order_and_nothing_else():
    reply = [sentence(0, "I'm well, thank you for asking."), sentence(1, "No.", "replace", "x"),
             sentence(2, "And you?"), done()]
    async with FakeEngine(reply, says("Good.")) as engine:
        host, ports, capture, events = client_host(engine, ["how are you", "very well today"])
        await converse(host, capture)
    assert spoken(ports) == ["I'm well, thank you for asking.", "No.", "And you?", "Good."]
    assert [a["text"] for a in engine.asked] == ["how are you", "very well today"]
    assert "sessionId" not in engine.asked[0]
    assert engine.asked[1]["sessionId"] == "engine-session"     # the engine keeps the thread
    assert engine.asked[0]["turnId"] != engine.asked[1]["turnId"]
    phases = [d["phase"] for k, d in events if k == "wake.reply" and d["turn"] == 1]
    assert phases[0] == "thinking" and "speaking" in phases and phases[-1] == "done"


async def test_a_slow_engine_is_waited_for_without_filler():
    config = VoiceConfig(max_turns=1, expressiveness="natural", thinking_after_s=0.05)
    async with FakeEngine([0.6, *says("Here it is.")]) as engine:
        host, ports, capture, _ = client_host(engine, ["how are you"], config=config)
        await converse(host, capture)
    assert spoken(ports) == ["Here it is."]


async def test_the_unavailable_line_when_the_engine_is_down_and_a_reply_when_it_is_back():
    engine = FakeEngine(says("Back again."))
    await engine.up()
    host, ports, capture, _ = client_host(engine, ["how are you", "are you there"])
    await engine.down()
    await ports.delegate.warm()
    real = ports.delegate.reply

    async def reply(text, *a, **kw):
        if text == "are you there":
            await engine.up()
        return await real(text, *a, **kw)

    ports.delegate.reply = reply
    await converse(host, capture)
    await engine.down()
    assert spoken(ports) == [UNAVAILABLE_LINE, "Back again."]
    assert [a["text"] for a in engine.asked] == ["are you there"]   # nothing was kept to resend


async def test_a_reply_lost_part_way_says_so():
    async with FakeEngine([sentence(0, "The first thing is this."), "drop"]) as engine:
        host, ports, capture, _ = client_host(engine, ["how are you"])
        await converse(host, capture)
    assert spoken(ports) == ["The first thing is this.", UNAVAILABLE_LINE]


async def test_a_closing_phrase_is_answered_by_the_engine_and_ends_the_conversation():
    async with FakeEngine(says("Bye for now.")) as engine:
        host, ports, capture, _ = client_host(engine, ["goodbye", "never heard"],
                                              config=VoiceConfig())
        await converse(host, capture)
    assert spoken(ports) == ["Bye for now."] and len(engine.asked) == 1


async def test_the_engine_ends_the_conversation():
    async with FakeEngine(says("See you soon.", end=True)) as engine:
        host, ports, capture, _ = client_host(engine, ["we are finished here", "never heard"],
                                              config=VoiceConfig())
        await converse(host, capture)
    assert spoken(ports) == ["See you soon."] and len(engine.asked) == 1


async def test_a_spoken_control_is_the_engines_to_answer():
    async with FakeEngine(says("A bit louder, then.")) as engine:
        host, ports, capture, _ = client_host(engine, ["turn it up please", "just wait a bit"])
        await converse(host, capture)
    assert spoken(ports) == ["A bit louder, then."]
    assert len(engine.asked) == 1                                # "wait" is answered by a sound


@pytest.mark.parametrize("question, asked", [("Shall I set it?", 2), ("It is set.", 1)])
async def test_one_word_answers_a_question_and_is_otherwise_a_noise(question, asked):
    async with FakeEngine(says(question)) as engine:
        host, _, capture, _ = client_host(engine, ["set a reminder", "yes"],
                                          config=VoiceConfig(no_speech_limit_s=5))
        await converse(host, capture)
    assert len(engine.asked) == asked


async def test_an_interruption_stops_the_voice_and_the_engine():
    long = "This is a long first sentence that keeps going for quite some time indeed."
    async with FakeEngine([sentence(0, long), "hang"], says("Sure.")) as engine:
        engine.names_session = True
        host, ports, capture, _ = client_host(
            engine, ["tell me a story", "actually something else"],
            make=lambda **kw: sim_ports([Burst(1500, 600, 0.2)], **kw))
        await converse(host, capture)
        for _ in range(100):
            if engine.dropped:
                break
            await asyncio.sleep(0.01)
    stopped_ms, silent_ms, _heard = ports.audio_out.stops[0]
    assert silent_ms - stopped_ms <= 40                          # one playback slice
    assert engine.dropped == 1
    assert [a["text"] for a in engine.asked] == ["tell me a story", "actually something else"]
    assert engine.asked[1]["sessionId"] == "engine-session"      # still the same conversation


async def test_stop_said_over_the_voice_is_not_sent():
    """The engine may have sent the whole reply already: to it, "stop" would end the conversation."""
    long = "This is a long first sentence that keeps going for quite some time indeed."
    async with FakeEngine(says(long, long), says("Yes.", end=True)) as engine:
        host, ports, capture, _ = client_host(
            engine, ["tell me a story", "stop", "are you there"], config=VoiceConfig(),
            make=lambda **kw: sim_ports([Burst(1500, 600, 0.2)], **kw))
        await converse(host, capture)
    assert ports.audio_out.stops
    assert [a["text"] for a in engine.asked] == ["tell me a story", "are you there"]


async def test_the_engine_is_told_what_was_heard_as_a_count_and_never_in_words():
    long = "This is a long first sentence that keeps going for quite some time indeed."
    async with FakeEngine(says(long, long), says("Sure.")) as engine:
        engine.names_session = True
        host, ports, capture, _ = client_host(
            engine, ["tell me a story", "actually something else"],
            make=lambda **kw: sim_ports([Burst(1500, 600, 0.2)], **kw))
        await converse(host, capture)
        for _ in range(100):
            if len(engine.heard) >= 2:
                break
            await asyncio.sleep(0.01)
    cut, whole = engine.heard
    assert (cut["cut"], cut["clauses"], cut["turnId"]) == (True, 0, engine.asked[0]["turnId"])      # both were sent, none was over
    assert (whole["cut"], whole["clauses"]) == (False, 1) and whole["soundMs"] >= 0
    assert set(cut) | set(whole) <= {"turnId", "clauses", "cut", "pauseMs", "writtenMs", "soundMs", "networkMs", "voiceMs", "stopMs", "sound"}


async def test_louder_is_done_here_and_said_with_a_sound():
    up = [done(route="control.volume_up")]
    async with FakeEngine(up, [done(route="control.slower")], says("Yes.", end=True)) as engine:
        host, ports, capture, _ = client_host(engine, ["louder please", "slow down please",
                                                       "is that better"], config=VoiceConfig())
        levels = []
        real = ports.talker._scaled
        ports.talker._scaled = lambda pcm: levels.append(ports.talker._level.volume) or real(pcm)
        await converse(host, capture)
    assert spoken(ports) == ["Yes."] and levels and min(levels) > 1.0
    assert ports.audio_out.files.count(CHIME_ERR) == 1            # one pace: it cannot
    assert ports.talker._level.volume == 1.0                      # the next one starts as usual


# ── the gate ─────────────────────────────────────────────────────────────────


async def test_the_gate_lets_through_what_the_engine_sent_and_nothing_else():
    async with FakeEngine(says("I found three results, and here is the first.")) as engine:
        delegate = EngineDelegate(EngineLink(engine.address))
        gate = EngineGate(delegate)
        assert gate.check(UNAVAILABLE_LINE).decision == GATE_REFUSE       # not unasked, either
        stream = await delegate.reply("hello there", "s")
        async for _ in stream.sentences:
            pass
        for clause in ("I found three results,", "and here is the first."):
            assert gate.check(clause).decision == GATE_PASS
        assert gate.check("Anything else.").decision == GATE_REFUSE
        await delegate.reply("another", "s")                              # a new turn starts empty
        assert gate.check("and here is the first.").decision == GATE_REFUSE


@pytest.mark.parametrize("profile", ["personal", "ideascribe", "senior_care", "classroom"])
def test_the_local_lines_pass_every_products_policy(profile):
    for line in (UNAVAILABLE_LINE, LOST_LINE):
        assert policy_gate(profile).check(line).decision == GATE_PASS


# ── one voice ────────────────────────────────────────────────────────────────


async def test_there_is_no_second_voice_behind_caramel(monkeypatch, tmp_path):
    from app.local.config import Config
    from app.local.voice import voice_provider

    monkeypatch.setattr(voice_provider, "preflight", lambda settings: "")
    talker = build_voice(Config(voice_provider="caramel", caramel_weights_dir=str(tmp_path)))
    assert isinstance(talker._fallback, _NoOtherVoice)
    await talker.warm()                                  # the folder is empty: the load fails
    assert await talker.wait_ready() is False
    assert [c async for c in talker.stream("Hello.")] == []
    assert (await talker.fixed("Hello.")).size == (await talker.line("Hello.")).size == 0


# ── the acknowledgement and the first words ──────────────────────────────────


async def _acknowledged(levels, monkeypatch, *, plays: int = 0):
    """The cue's part of a session: `levels` are the chunks the microphone hears after the wake;
    the cue, once started, plays for `plays` of them. Returns (cues played, times it was cut)."""
    async with FakeEngine() as engine:
        host, ports, _, _ = client_host(engine, ["x"])
    monkeypatch.setattr(client_host_mod, "cue_audio", lambda path, rate: np.ones(240, np.float32))
    for _ in range(130):
        host._room.offer(np.full(CHUNK_FRAMES, 0.002, dtype=np.float32))
    host._open = base.SessionContext()
    out, left = ports.audio_out, [0]
    real = out.play

    async def play(pcm, rate, **kw):
        await real(pcm, rate, **kw)
        left[0] = plays

    monkeypatch.setattr(out, "play", play)
    monkeypatch.setattr(type(out), "is_playing", property(lambda self: left[0] > 0))
    task = host._play_cue(CHIME_ACK)
    await asyncio.sleep(0)
    (q,) = ports.audio_in.queues
    get = q.get

    async def one():
        left[0] -= 1
        return await get()

    q.get = one
    for level in levels:
        q.put_nowait(chunk(level))
    await asyncio.wait_for(task, 2)
    assert ports.audio_in.queues == [] and out.files == []
    return len(out.played), out.stops


QUIET = [0.002] * (int(0.45 * SAMPLE_RATE / CHUNK_FRAMES) + 2)
VOICE = [0.05] * 4


async def test_the_cue_is_left_out_while_the_person_is_talking(monkeypatch):
    assert await _acknowledged([0.002, *VOICE], monkeypatch) == (0, 0)


async def test_the_cue_plays_when_the_person_waits_for_it(monkeypatch):
    assert await _acknowledged(QUIET, monkeypatch) == (1, 0)
    assert await _acknowledged([0.002, 0.05, *QUIET], monkeypatch) == (1, 0)
    assert await _acknowledged([*QUIET, *QUIET, *QUIET], monkeypatch, plays=20) == (1, 0)


async def test_the_cue_gives_way_when_the_person_starts(monkeypatch):
    assert await _acknowledged([*QUIET, *VOICE, *QUIET], monkeypatch, plays=20) == (1, 1)


def test_the_cue_is_the_sound_file_at_the_playback_rate(tmp_path):
    import soundfile as sf

    from app.local.voice_client.host import cue_audio

    tone = 0.5 * np.sin(2 * np.pi * 440 * np.arange(9600) / 48_000)
    sf.write(tmp_path / "cue.wav", np.stack([np.pad(tone, (0, 48_000))] * 2, axis=1), 48_000)
    cue = cue_audio(str(tmp_path / "cue.wav"), 24_000)
    assert abs(len(cue) - 4800) < 60 and 0.4 < float(np.abs(cue).max()) < 0.6    # no silent tail


def _sound(*parts) -> np.ndarray:
    """(seconds, level) after (seconds, level), over the noise of a room."""
    rng = np.random.default_rng(1)
    return np.concatenate([rng.normal(0, level, int(s * SAMPLE_RATE)) for s, level in parts]
                          ).astype(np.float32)


ROOM = 0.0015


@pytest.mark.parametrize("audio, dropped_s", [
    # the rest of "vox", with the stop inside it, then the person waits
    (_sound((0.2, 0.08), (0.1, ROOM), (0.25, 0.02), (0.4, ROOM), (0.6, 0.08)), 0.55),
    (_sound((0.3, 0.08), (0.2, ROOM)), 0.3),                     # still waiting when it was heard
    # the person runs on: every word is kept
    (_sound((0.2, 0.08), (0.1, ROOM), (0.2, 0.02), (0.1, ROOM), (1.5, 0.08)), 0),
    (_sound((0.9, 0.08), (0.5, ROOM)), 0),                       # a short request, then quiet
    (_sound((0.4, ROOM), (0.8, 0.08)), 0),                       # nothing of the phrase was left
    (_sound((0.2, 0.08), (0.05, ROOM)), 0),
    (np.zeros(0, dtype=np.float32), 0),
])
def test_the_rest_of_the_wake_phrase_is_not_the_request(audio, dropped_s):
    kept = without_phrase_tail(audio, ROOM)
    dropped = (len(audio) - len(kept)) / SAMPLE_RATE
    if dropped_s:
        assert abs(dropped - dropped_s) <= 0.03
    else:                                       # silence before the request may go, never sound
        assert float(np.abs(audio[:len(audio) - len(kept)]).max(initial=0)) < 5 * ROOM


# ── the microphone is open only while it is wanted ───────────────────────────


class Mic(FakeAudioIn):
    is_open = False

    async def start(self):
        self.is_open = True

    async def stop(self):
        self.is_open = False

    def subscribe(self):
        return EndlessQueue()


async def _until(cond):
    for _ in range(400):
        if cond():
            return True
        await asyncio.sleep(0.005)
    return False


async def test_armed_opens_the_microphone_and_off_closes_it():
    async with FakeEngine() as engine:
        mic = Mic()
        host, _, _, events = client_host(engine, [], audio_in=mic)
        host.start()
        await asyncio.sleep(0.05)
        assert host.state is WakeState.OFF and not mic.is_open and events == []
        assert host.arm()
        assert events == []                       # not said before the microphone is open
        assert await _until(lambda: mic.is_open and events)
        assert events[-1][1]["state"] == "armed"
        host.disarm()
        assert await _until(lambda: not mic.is_open)
        await host.stop()


async def test_a_conversation_started_by_hand_leaves_no_open_microphone():
    async with FakeEngine([0.3, *says("Hello.", end=True)]) as engine:
        mic = Mic()
        host, ports, _, _ = client_host(engine, ["hello there"], audio_in=mic)
        assert await host.start_now() and mic.is_open
        assert await _until(lambda: not mic.is_open)
        assert host.state is WakeState.OFF and spoken(ports) == ["Hello."]


def test_the_persons_settings_are_taken_and_wrong_ones_left():
    scope = ClientScope()
    scope.take({"voice_id": "caramel-2-male", "end_phrases": ["that will do", 3]})
    assert scope.settings.voice_id == "caramel-2-male"
    assert scope.settings.end_phrases == ("that will do",)
    scope.take({"voice_id": None, "end_phrases": "stop"})
    assert scope.settings.voice_id == "" and scope.settings.end_phrases == ()


async def test_no_words_reach_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    async with FakeEngine(says("A private answer, spoken at some length."), ["drop"]) as engine:
        host, _, capture, _ = client_host(engine, ["a private question", "private again"])
        await converse(host, capture)
    text = "\n".join(caplog.handler.format(r) for r in caplog.records)
    assert "turn=1" in text and "private" not in text.lower()


@pytest.mark.asyncio
async def test_the_app_gets_what_the_answer_looks_like_with_the_first_words():
    card = {"kind": "agenda", "timeZone": "America/Toronto", "items": [], "more": False}
    look = {"route": "apple", "ms": 21, "cards": [card]}
    seen = {"event": "look", "data": look}
    async with FakeEngine([seen, *says("You have two events.", "At ten, Tea.")], says("Good night.")) as engine:
        host, _ports, capture, events = client_host(engine, ["what is on tomorrow", "good night"])
        await converse(host, capture)
        replies = [d for k, d in events if k == "wake.reply"]
    first = [d for d in replies if d["turn"] == 1]
    assert "look" not in first[0] and first[0]["phase"] == "thinking"
    assert all(d["look"] == look for d in first[1:]) and first[-1]["phase"] == "done"
    assert all("look" not in d for d in replies if d["turn"] == 2)       # the next answer has none of its own
