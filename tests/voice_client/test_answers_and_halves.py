"""On a voice client: the answer of background work is said while its conversation is open, and a sentence said in two halves is one question.

The host, the delegate, the gate and the link are the real ones; the engine, the microphone, the recognizer and the voice are fakes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from voxscribe.session.ports import TurnDecision

from app.local.voice.host import VoiceConfig
from app.local.voice_client import runs as runs_mod
from app.local.voice_client.going_on import joined, without_wake_rest
from app.local.voice_client.host import ClientHost
from app.local.voice_client.link import EngineAddress, EngineLink, Line
from app.local.voice_client.ports import (
    UNAVAILABLE_LINE,
    EngineDelegate,
    EngineGate,
    SessionLedger,
    Volume,
)
from tests.voice.unit.fakes import FRAMES_PER_TURN, FakeRecognizer, PauseSpeech, chunk, sim_ports

from .fake_engine import FakeEngine, done, says, sentence


class Runs(EngineLink):
    """The link, with one run whose state and lines the test decides."""

    def __init__(self, address) -> None:
        super().__init__(address)
        self.state_of, self.lines, self.fetched = "running", {False: "The answer is four.", True: "That takes longer."}, []
        self.only_talk, self.taken_back = True, []

    async def take_back(self, turn_id):
        self.taken_back.append(turn_id)
        return self.only_talk

    async def run_state(self, run_id):
        return self.state_of

    async def run_line(self, run_id, *, late=False):
        self.fetched.append((run_id, late))
        return Line(said) if (said := self.lines.pop(late, None)) else None


class OnlyWords(PauseSpeech):
    """Closes a turn only when the recognizer has words for it: otherwise the room is silent, and the turn stays open."""

    def __init__(self, recognizer) -> None:
        super().__init__()
        self.recognizer = recognizer

    def process(self, pcm):
        self.quiet += 1
        if self.recognizer.opened <= len(self.recognizer.turns) and self.quiet >= FRAMES_PER_TURN:
            return [TurnDecision(closes_turn=True, action="close", silence_ms=0)]
        return []


def with_run(*texts: str) -> list:
    end = done(route="delegate")
    return [*(sentence(i, t) for i, t in enumerate(texts)), end | {"data": end["data"] | {"runId": "run-1"}}]


def a_client(engine, heard, *, bursts=(), idle_s=3.0, speech=None):
    link = Runs(engine.address)
    delegate, recognizer = EngineDelegate(link), FakeRecognizer(heard)
    ports, capture = sim_ports(list(bursts), recognizer=recognizer, delegate=delegate, gate=EngineGate(delegate), store=SessionLedger(delegate, link),
                               speech=speech or OnlyWords(recognizer))
    ports.talker = Volume(ports.talker)
    host = ClientHost(VoiceConfig(conv_idle_s=idle_s, no_speech_limit_s=1e9), ports, publish=lambda *_: None)
    return host, ports, capture, link


async def talk(host, capture, *, detector="fake"):
    await asyncio.wait_for(host.run_session(capture, score=0.9, detector=detector), 20)
    await host.runs.stop()


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    monkeypatch.setattr(runs_mod, "ASK_S", 0.02)


async def test_an_answer_that_comes_later_is_said_in_the_silence_and_the_conversation_waits_for_it():
    async with FakeEngine(with_run("Let me look.")) as engine:
        host, ports, capture, link = a_client(engine, ["what do my books say about rest"])
        talking = asyncio.create_task(talk(host, capture))
        await asyncio.sleep(0.5)                # many idle limits of the room's own clock
        assert not talking.done() and link.fetched == []
        link.state_of = "finished"
        host.runs.happened("run-1")
        await talking
    assert ports.talker.synthesized == ["Let me look.", "The answer is four."] and link.fetched == [("run-1", False)]


async def test_what_takes_too_long_is_said_and_the_answer_still_comes_while_the_conversation_is_open(monkeypatch):
    monkeypatch.setattr(runs_mod, "WAIT_S", 0.2)
    async with FakeEngine(with_run("Let me look.")) as engine:
        host, ports, capture, link = a_client(engine, ["what do my books say about rest"], idle_s=1e6)
        talking = asyncio.create_task(talk(host, capture))
        await asyncio.sleep(0.6)
        assert ports.talker.synthesized == ["Let me look.", "That takes longer."] and not host.runs.owes() and host.runs.waiting
        link.state_of = "finished"
        await asyncio.sleep(0.3)
        assert ports.talker.synthesized[-1] == "The answer is four."
        await host.end_session()
        await talking


@pytest.mark.parametrize("state", ["cancelled", "delivered"])
async def test_a_run_that_was_cancelled_or_told_already_is_not_said(state):
    async with FakeEngine(with_run("Let me look.")) as engine:
        host, ports, capture, link = a_client(engine, ["what do my books say about rest"])
        link.state_of = state
        await talk(host, capture)
    assert ports.talker.synthesized == ["Let me look."] and link.fetched == []


async def test_a_muted_conversation_is_not_kept_open_for_an_answer(monkeypatch):
    from app.local.voice import host as base

    monkeypatch.setattr(base, "MUTE_HOLD_S", 0.1)
    async with FakeEngine(with_run("Let me look.")) as engine:
        host, _ports, capture, link = a_client(engine, ["what do my books say about rest"], idle_s=1e6)
        talking = asyncio.create_task(talk(host, capture))
        await asyncio.sleep(0.2)
        assert host.set_muted(True)
        await asyncio.wait_for(talking, 5)
    assert link.fetched == []


async def test_nothing_is_said_into_a_conversation_that_is_over():
    async with FakeEngine(with_run("Let me look.")) as engine:
        host, ports, capture, link = a_client(engine, ["what do my books say about rest"])
        talking = asyncio.create_task(host.run_session(capture, score=0.9, detector="fake"))
        await asyncio.sleep(0.2)
        await host.end_session()
        await talking
        link.state_of = "finished"
        host.runs.happened("run-1")
        await asyncio.sleep(0.2)
    assert link.fetched == [] and not host.runs.waiting
    assert await host.say_run("run-1", False) is False


async def test_the_engine_is_asked_for_a_run_and_its_line_and_an_engine_that_is_away_is_said_when_the_time_is_over():
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.method, request.url.raw_path.decode()))
        if request.method == "GET":
            return httpx.Response(200, json={"id": "r1", "state": "finished"})
        return httpx.Response(200, json={"sentences": [{"text": "It did not work.", "decision": "pass", "category": "ok"}], "policyVersion": "v"})

    link = EngineLink(EngineAddress("http://127.0.0.1:9", "t"), transport=httpx.MockTransport(answer))
    assert await link.run_state("r1") == "finished" and await link.run_line("r1") == "It did not work." and await link.run_line("r1", late=True)
    assert asked == [("GET", "/v1/runs/r1"), ("POST", "/v1/runs/r1/line"), ("POST", "/v1/runs/r1/line?late=true")]
    await link.close()

    def gone(_request):
        raise httpx.ConnectError("x")

    away = EngineLink(EngineAddress("http://127.0.0.1:9", "t"), transport=httpx.MockTransport(gone))
    delegate = EngineDelegate(away)
    assert await delegate.run_line("r1") is None and await delegate.run_line("r1", late=True) == UNAVAILABLE_LINE
    assert delegate.may_say(UNAVAILABLE_LINE) and await delegate.run_state("r1") is None
    await away.close()


# ── the second half of a sentence ────────────────────────────────────────────


class Speaking:
    """Capture on the sim's clock: a voice from `start` to `end`, counted in reads after the first turn has closed."""

    def __init__(self, inner, recognizer, start: int, end: int) -> None:
        self.inner, self.recognizer, self.start, self.end, self.n = inner, recognizer, start, end, 0

    async def get(self):
        quiet = await self.inner.get()
        if self.recognizer.closed:
            self.n += 1
            if self.start <= self.n < self.end:
                return chunk(0.2)
        return quiet

    def get_nowait(self):
        raise asyncio.QueueEmpty

    def empty(self) -> bool:
        return True


async def halves(engine, heard, words, *, start=3, end=30, only_talk=True):
    host, ports, capture, link = a_client(engine, heard, speech=PauseSpeech())
    link.only_talk, ports.link = only_talk, link
    recognizer = ports.recognizer
    recognizer.closed = False
    recognizer.confirm_words = lambda _pcm: [SimpleNamespace(word=w) for w in words]
    begun = ports.delegate.reply

    async def reply(*a, **kw):
        recognizer.closed = True
        return await begun(*a, **kw)

    ports.delegate.reply = reply
    await talk(host, Speaking(capture, recognizer, start, end))
    return ports


async def test_a_second_half_that_comes_before_the_answer_makes_one_question():
    async with FakeEngine([0.5, *says("Lisbon is nice.")], says("Far away.", end=True)) as engine:
        ports = await halves(engine, ["I would like to know.", "how far away the moon is"], ["how", "far", "away"])
    assert [a["text"] for a in engine.asked] == ["I would like to know.", "I would like to know how far away the moon is"]
    assert ports.talker.synthesized == ["Far away."]


async def test_one_word_is_a_second_half_too():
    async with FakeEngine([0.5, *says("A capital is a city.")], says("Lisbon.", end=True)) as engine:
        await halves(engine, ["What is the capital of?", "Portugal"], ["Portugal"])
    assert [a["text"] for a in engine.asked] == ["What is the capital of?", "What is the capital of Portugal"]


@pytest.mark.parametrize("words", [[], ["mm", "hm"], ["Thank", "you."]])
async def test_a_noise_before_the_answer_changes_nothing(words):
    async with FakeEngine([0.3, *says("Far away.", end=True)]) as engine:
        ports = await halves(engine, ["how far away is the moon"], words)
    assert len(engine.asked) == 1 and ports.talker.synthesized == ["Far away."]


async def test_when_the_second_half_has_no_words_after_all_the_first_is_answered():
    async with FakeEngine([0.5, *says("Too early.")], says("Far away.", end=True)) as engine:
        ports = await halves(engine, ["how far away is the moon", ""], ["and", "the"])
    assert [a["text"] for a in engine.asked] == ["how far away is the moon"] * 2 and ports.talker.synthesized == ["Far away."]


async def test_what_was_done_for_the_first_half_is_said_and_the_rest_is_a_turn_of_its_own():
    async with FakeEngine([0.5, *says("Ten minute timer, starting now.")], says("I have one timer.", end=True)) as engine:
        ports = await halves(engine, ["set a timer for ten minutes", "and thirty seconds"], ["and", "thirty", "seconds"], only_talk=False)
    assert [a["text"] for a in engine.asked] == ["set a timer for ten minutes", "and thirty seconds"]
    assert ports.talker.synthesized == ["Ten minute timer, starting now.", "I have one timer."] and len(ports.link.taken_back) == 1
    assert engine.asked[0]["turnId"] == ports.link.taken_back[0]


async def test_anything_but_a_clear_yes_of_the_engine_is_a_no():
    for answer in (httpx.Response(404, json={"error": "not_found"}), httpx.Response(200, json={}), httpx.Response(200, json={"takenBack": "true"}), httpx.Response(200, text="x")):
        link = EngineLink(EngineAddress("http://127.0.0.1:9", "t"), transport=httpx.MockTransport(lambda _r, answer=answer: answer))
        assert await link.take_back("t1") is False
        await link.close()
    asked = []
    link = EngineLink(EngineAddress("http://127.0.0.1:9", "t"), transport=httpx.MockTransport(lambda r: asked.append(r.url.path) or httpx.Response(200, json={"takenBack": True})))
    assert await link.take_back("t1") is True and asked == ["/v1/voice/turns/t1/take-back"]
    assert await EngineDelegate(link).take_back() is False          # nothing was sent
    await link.close()


async def test_the_answer_of_work_is_awaited_also_when_the_reply_that_began_it_is_interrupted():
    begun = [{"event": "run", "data": {"runId": "run-1"}}, sentence(0, "Let me look."), "hang"]
    async with FakeEngine(begun) as engine:
        link, seen = EngineLink(engine.address), []
        delegate = EngineDelegate(link)
        delegate.on_run = lambda run, conversation: seen.append(run)
        reply = await delegate.reply("what do my books say about rest", "s", turn_id="t1")
        assert await anext(reply.sentences) == "Let me look."
        await reply.sentences.aclose()
        await link.close()
    assert seen == ["run-1"]


async def test_a_fault_while_listening_leaves_nothing_running(monkeypatch):
    from app.local.voice.host import VoiceHost

    async def broken(*_a, **_kw):
        await asyncio.sleep(0)
        raise RuntimeError("the capture broke")

    monkeypatch.setattr(VoiceHost, "_listen", broken)
    async with FakeEngine() as engine:
        host, ports, capture, _ = a_client(engine, [])
        host.runs._tasks["run-1"] = asyncio.create_task(asyncio.sleep(60))
        with pytest.raises(RuntimeError):
            await host._listen(ports, capture, None, 2, True, SimpleNamespace(), SimpleNamespace(words=False))
        assert not [t for t in asyncio.all_tasks() if t.get_name() == "voice-line-ready"]
        await host.runs.stop()


async def test_stop_is_no_second_half_and_the_question_is_dropped():
    async with FakeEngine([0.5, *says("Too early.")], says("No.", end=True)) as engine:
        ports = await halves(engine, ["how far away is the moon", "stop"], ["stop"])
    assert [a["text"] for a in engine.asked] == ["how far away is the moon"] and ports.talker.synthesized == []


@pytest.mark.parametrize("heard, meant", [
    ("box what time is it in Tokyo?", "What time is it in Tokyo?"), ("Fox what time is it in Tokyo?", "What time is it in Tokyo?"),
    ("Hey Vox, what time is it?", "What time is it?"), ("Vox tell me a joke", "Tell me a joke"),
    ("Fox hunting is cruel.", "Fox hunting is cruel."), ("Box it up.", "Box it up."), ("Works for me.", "Works for me."), ("Vox", "Vox"),
    ("Fox is an animal.", "Fox is an animal."), ("Box office hits this week?", "Box office hits this week?")])
def test_what_is_left_of_the_wake_phrase_is_taken_off(heard, meant):
    assert without_wake_rest(heard) == meant


@pytest.mark.parametrize("detector, asked", [("fake", "What time is it in Tokyo"), ("trigger", "box what time is it in Tokyo")])
async def test_it_is_taken_off_only_right_after_the_wake_phrase(detector, asked):
    async with FakeEngine(says("Noon."), says("No.", end=True)) as engine:
        host, _ports, capture, _ = a_client(engine, ["box what time is it in Tokyo", "box what about Oslo"])
        await talk(host, capture, detector=detector)
    assert [a["text"] for a in engine.asked] == [asked, "box what about Oslo"]


def test_two_halves_are_joined_without_the_mark_between_them():
    assert joined("What is the capital of?", " Portugal ") == "What is the capital of Portugal"
