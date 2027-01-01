"""The last words of a turn are written down once, while the pause is judged (VOX-RPL-001), and a long conversation goes along whole."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from voxscribe.session.ports import TurnDecision

from app.local import companion, llm_adapter, pre_router, providers
from app.local.turns import one
from app.local.voice.adapters.asr_whisper import WhisperRecognizer
from app.local.voice.partials import HeadStart, StablePartial

FRAME = 512
TONE = (np.sin(np.arange(FRAME) * 2 * np.pi * 220 / 16_000) * 0.2).astype(np.float32)
QUIET = np.zeros(FRAME, dtype=np.float32)
ONE_VOX = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(one_vox=True, voice_mode="personal"), profile=SimpleNamespace(mode="personal")))


class Recorder:
    """An ASR provider that says how much sound it was given."""

    def __init__(self) -> None:
        self.asked: list[int] = []

    def transcribe(self, samples, sample_rate, session_id, initial_prompt=None):
        self.asked.append(len(samples))
        return [SimpleNamespace(text=f"decode {len(self.asked)}", t_start_ms=0, t_end_ms=100)]


def _stream(quick: bool):
    asr = Recorder()
    stream = WhisperRecognizer(asr, SimpleNamespace(quick_words=quick, live_vad_mode="adaptive"), confirm=lambda *_a, **_k: ()).open_stream("s")
    for _ in range(10):
        stream.push(QUIET)
    return asr, stream


def test_the_words_before_a_pause_are_decoded_in_it_and_not_again_at_its_end():
    asr, stream = _stream(True)
    for _ in range(35):
        stream.push(TONE)
    before = len(asr.asked)
    for _ in range(12):                         # under the half second at which the stream closes an utterance
        stream.push(QUIET)
    assert len(asr.asked) == before + 1
    assert [s.text for s in stream.flush()] == [f"decode {before + 1}"] and len(asr.asked) == before + 1


def test_who_goes_on_speaking_is_decoded_again_and_without_the_switch_it_is_as_before():
    asr, stream = _stream(True)
    for frame in [TONE] * 35 + [QUIET] * 12 + [TONE] * 20:
        stream.push(frame)
    seen = len(asr.asked)
    assert stream.flush()[0].text == f"decode {seen + 1}"
    asr, stream = _stream(False)
    for frame in [TONE] * 35 + [QUIET] * 12:
        stream.push(frame)
    seen = len(asr.asked)
    assert stream.flush()[0].text == f"decode {seen + 1}"


class Model:
    """A stand-in for the recognizer's model: `loops` writes as many tokens as it may."""

    def __init__(self, loops: bool) -> None:
        self.loops, self.windows = loops, []

    def encode(self, features):
        self.windows.append(features.shape[1])

    def transcribe(self, audio, **kw):
        features = np.zeros((80, 3000), dtype=np.float32)
        features[:, :len(audio) // 160] = 1
        self.encode(features)
        most = kw.get("max_new_tokens")
        return iter([SimpleNamespace(text="hi", tokens=[1] * (most if self.loops and most else 3), compression_ratio=1.0, avg_logprob=-0.2)]), None


def test_a_short_window_is_read_and_a_decode_that_goes_round_in_circles_is_done_again_whole():
    for loops, windows in ((False, [1000]), (True, [1000, 3000])):
        model = Model(loops)
        found, _ = providers._ProbedModel(model, providers._NoSpeechProbe(), short_window=True).transcribe(np.zeros(32_000, dtype=np.float32))
        assert [s.text for s in found] == ["hi"] and model.windows == windows


def test_an_answer_is_got_ready_again_when_the_last_words_come_during_the_pause():
    said, sent = ["how do rainbows"], []
    early = HeadStart(SimpleNamespace(prepare=sent.append, withdraw=lambda: sent.append("-")), lambda: said[0], lambda _s: True)
    quiet = SimpleNamespace(speaking=False, silence_ms=lambda: 300)
    early.on(None, SimpleNamespace(speaking=False, silence_ms=lambda: 100))
    assert sent == []
    said[0] = "How do rainbows form?"
    early.on(None, quiet)
    early.on(None, quiet)
    said[0] = "How do rainbows form over the sea?"
    early.on(TurnDecision(closes_turn=False, action="SilenceAction.HOLD", silence_ms=400), quiet)
    early.on(None, SimpleNamespace(speaking=True))
    assert sent == ["How do rainbows form?", "How do rainbows form over the sea?", "-"]


def test_the_first_minute_goes_along_and_a_conversation_that_is_too_long_loses_its_oldest_piece_at_once():
    talk = llm_adapter.Whole({"role": "user" if n % 2 == 0 else "assistant", "content": f"line {n}"} for n in range(160))
    assert llm_adapter.chat_messages("and now?", "PROMPT", talk, "")[1]["content"] == "line 0"
    assert llm_adapter.chat_messages("and now?", "PROMPT", list(talk), "")[1]["content"] == "line 150"
    long = llm_adapter.Whole(m | {"content": m["content"].ljust(190)} for m in talk)
    begins = long.begins()
    assert begins and begins % llm_adapter.WHOLE_STEP == 0
    assert llm_adapter.Whole([*long, {"role": "user", "content": "one more"}]).begins() == begins


HERE = SimpleNamespace(vox_timezone="America/Toronto")


def test_the_time_elsewhere_is_the_time_there():
    for asked, place in (("What time is it in Tokyo?", "Tokyo"), ("what's the time in new york right now", "New York"), ("Stop, what time is it in India", "India")):
        kind, said = pre_router.route(asked, HERE)
        assert kind == "clock" and f"in {place}, on " in said
    for asked in ("what time is it", "What day is it today?", "Stop, actually tell me what day it is today.", "what's today's date", "what is today", "what day of the week is it"):
        kind, said = pre_router.route(asked, HERE)
        assert kind == "clock" and " in " not in said, asked
    assert pre_router.route("what time is it in Narnia", HERE) == ("clock", "I don't know the time in Narnia.")       # not the time here


def test_a_clock_question_never_takes_a_name_to_the_web():
    for asked in ("what time is it for Zelda?", "what's the date for my wedding?", "what day is it at Orlo's school?", "what time is it in Zelda's kitchen?",
                  "what's the date in my notebook?", "what's the date in the letter from Orlo", "what day is it in our calendar", "what day is the concert"):
        route = pre_router.route(asked, HERE)
        assert route is None or route[0] == "clock", asked
        assert not one.looks_up(ONE_VOX, asked, route) or route is not None, asked


def test_the_day_of_a_date_is_worked_out_and_is_not_the_day_of_today():
    assert pre_router.route("What day of the week is March 14, 2027?", HERE) == ("clock", "March 14, 2027 is a Sunday.")
    assert pre_router.route("what day was the 20th of July 1969", HERE) == ("clock", "July 20, 1969 was a Sunday.")
    assert pre_router.route("What day is February 30, 2027?", HERE) == ("clock", "There is no such date.")
    assert pre_router.route("what is today's biggest question in physics", HERE)[0] == "search"


def test_a_control_with_something_else_beside_it_is_what_was_said():
    from app.local.voice.controls import ControlIntent, detect_control
    for asked in ("Hold on, how many days are there in March?", "What did you say about the sea?", "That car is too fast for me to drive", "One moment in that film was great"):
        assert detect_control(asked) is ControlIntent.NONE, asked
    for asked in ("Hold on.", "Can you talk a bit louder please?", "Sorry, what did you say?", "Vox, slow down a little"):
        assert detect_control(asked) is not ControlIntent.NONE, asked


def test_a_word_that_begins_a_lookup_does_not_when_the_words_are_talk():
    for talk in ("I find that quite funny", "Do you find meaning in work?", "That is good news, no?", "My recent favourite is a slow one", "Who is your favourite actor?", "Who painted the Mona Lisa?",
                 "How many days are there in March?", "Which year did it come out?", "What happens after we die?"):
        assert not one.looks_up(ONE_VOX, talk, pre_router.route(talk, None))
    for asked in ("Search the web for a bakery", "What's the latest news?", "What's the weather like?", "what time is it", "Who directed that film?", "who won the match today"):
        assert one.looks_up(ONE_VOX, asked, pre_router.route(asked, None))


class Early:
    """An answer that was begun early."""

    def __init__(self, suited) -> None:
        self.suited, self.stopped = suited, False

    def cancel(self) -> None:
        self.stopped = True


def test_an_early_answer_counts_only_when_it_is_taken_and_never_for_another_kind_of_moment(monkeypatch):
    monkeypatch.setattr(one, "persona", lambda _app, settings: (settings, False))
    settings = SimpleNamespace(style="")
    monkeypatch.setattr(one, "mooded", lambda app, s, text, note: (s, _planned(app, text), True))
    companion.clear()
    before = companion.state()
    early = Early(one.suit(ONE_VOX, settings, "you are quite funny"))
    assert companion.state() is before and not before.moves and early.suited.plan.situation == companion.PLAY        # thrown away: as it was
    _, note, kept = one.fitted(ONE_VOX, settings, "I lost my job today", None, early, None, None)
    assert kept is None and early.stopped and ONE_VOX.state.companion_plan.situation == companion.DISTRESS and "No joke" in note
    assert list(companion.state().moves) == [companion.DISTRESS]
    again = Early(one.suit(ONE_VOX, settings, "you are quite funny"))
    assert one.fitted(ONE_VOX, settings, "you are quite funny", None, again, None, None)[2] is again and not again.stopped
    assert list(companion.state().moves) == [companion.DISTRESS, companion.PLAY] or companion.state().moves[-1] != companion.DISTRESS
    old = Early(one.suit(ONE_VOX, settings, "you are quite funny"))
    _planned(ONE_VOX, "I am so alone")                      # something else was said since
    assert one.fitted(ONE_VOX, settings, "you are quite funny", None, old, None, None)[2] is None and old.stopped
    companion.clear()


def _planned(app, text: str) -> str:
    app.state.companion_plan = plan = companion.plan(app, text, card=companion.SelfCard())
    return plan.note()


async def test_the_spoken_reply_never_says_that_something_was_done():
    async def reply(*sentences):
        for sentence in sentences:
            yield sentence
    wish = "my dentist reminder can go"
    assert one.outright(ONE_VOX, wish) == ([one.deeds.cannot(wish)], "delegate", False)            # by code, and no model is asked
    assert one.outright(ONE_VOX, "tell me a joke about dentists") is None
    assert [s async for s in one.without_slips(reply("Rain again.", "I cleared it for you.", "Anything else?"), "what a week")] == ["Rain again.", one.deeds.UNDONE]
    talk = ["Love is a decision you make every morning.", "I'd take the second film."]
    assert [s async for s in one.without_slips(reply(*talk), "is love a feeling or a decision?")] == talk


def test_the_words_that_stand_in_for_a_late_decode_are_those_that_heard_the_most():
    partial = StablePartial()
    for text in ("Hum, a bit fake, whoa.", "Hmm, a bit vague. What am I doing here?", "Hmm, a bit vague. What are you doing hear?"):
        partial.update(text)
    assert partial.text == "Hmm, a bit vague. What am I doing here?"


def test_in_a_talk_about_a_series_its_plot_is_looked_up_and_only_there(monkeypatch):
    before = [{"role": "user", "content": "The finale of that series was terrible."}, {"role": "assistant", "content": "I liked the dragon."}]
    monkeypatch.setattr(one, "current_session", lambda: SimpleNamespace(history=before))
    for asked in ("Who killed the captain, do you remember?", "In The Long Way, what does the captain teach?", "How does it end?"):
        assert one.looks_up(ONE_VOX, asked, None), asked
    for talk in ("I still say the ending was bad.", "In your place, what would you watch?", "Who would you trust there?"):
        assert not one.looks_up(ONE_VOX, talk, None), talk
    monkeypatch.setattr(one, "current_session", lambda: SimpleNamespace(history=[{"role": "user", "content": "I was in the garden."}]))
    assert not one.looks_up(ONE_VOX, "Who killed the roses, do you remember?", None) and not one.looks_up(ONE_VOX, "In Lisbon, what do people eat?", None)


async def test_a_comparison_is_heard_now_and_then_and_not_in_every_reply():
    async def reply(*sentences):
        for sentence in sentences:
            yield sentence
    spoken, out = one.Spoken(), []
    for _ in range(one.LIKENESS_EVERY + 2):
        out.append([s async for s in one.without_slips(reply("It builds trust like a good bridge, and that lasts.", "Like a tree in the wind."), "", spoken)])
    assert out[0][0] == "It builds trust like a good bridge, and that lasts."
    assert all(said == ["It builds trust, and that lasts."] for said in out[1:one.LIKENESS_EVERY])
    assert out[one.LIKENESS_EVERY + 1][0] == out[0][0] or out[one.LIKENESS_EVERY][0] == out[0][0]
    told = [s async for s in one.without_slips(reply("You described it like a long walk."), "What did I say about work?", spoken)]
    assert told == ["You described it like a long walk."]
    for stays in ("Love is like a habit.", "It feels like the sea.", "I like the sea.", "Would you like a tip?"):
        assert one.plainer(stays) == stays


async def test_a_name_that_they_gave_is_not_contradicted_from_memory():
    async def reply(*sentences):
        for sentence in sentences:
            yield sentence
    for asked in ("Who wrote that book on engines, was it Ada Lovelace?", "That song is by Ada Lovelace, right?"):
        assert [s async for s in one.without_slips(reply("Not quite.", "It's Bea Miller."), asked)] == [one.UNSURE], asked
        assert [s async for s in one.without_slips(reply("Yes, Ada Lovelace.", "A good one."), asked)] == ["Yes, Ada Lovelace.", "A good one."]
    assert [s async for s in one.without_slips(reply("No, trains first."), "Is it better to build roads?")] == ["No, trains first."]


@pytest.mark.parametrize("text, round_", [("But I saw it. It was the cook who won. But I saw it. It was the cook who won.", True), ("No, no, no, that is not what I meant at all.", False),
                                          ("First you sign, then you find the bugs, and then you sign again.", False)])
def test_a_decode_that_says_the_same_twice_over_goes_round(text, round_):
    assert providers._goes_round(text) is round_


def test_a_view_is_no_lookup_though_it_speaks_of_today(monkeypatch):
    for talk in ("She had no phone. Would she be a better leader today or a worse one?", "Do you think people are kinder now?"):
        assert not one.looks_up(ONE_VOX, talk, pre_router.route(talk, None)), talk
    for asked in ("Would you look up the latest score?", "What's the news today?"):
        assert one.looks_up(ONE_VOX, asked, pre_router.route(asked, None)), asked
    monkeypatch.setattr(one, "current_session", lambda: SimpleNamespace(history=[{"role": "user", "content": "I finished the series."}]))
    assert one.looks_up(ONE_VOX, "Who becomes the captain at the end of that series?", None)


def test_a_picture_that_comes_back_too_often_is_named_to_the_model(monkeypatch):
    replies = ["A lantern in the fog.", "Trust is a lantern.", "Plain words here.", "Hang up the lantern."]
    monkeypatch.setattr(one, "current_session", lambda: SimpleNamespace(history=[{"role": "assistant", "content": r} for r in replies]))
    assert one.worn("Tell me more.").endswith(": lantern.") and one.worn("Why the lantern?") == ""


async def test_a_summary_waits_for_a_whole_talk_and_for_one_in_writing(monkeypatch):
    from app.local.voice import replying

    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(providers="local")))
    monkeypatch.setattr(replying, "_heard_at", None)
    monkeypatch.setattr(replying, "_wrote_at", None)
    assert replying.AT_MOST_S >= 3600
    replying.wrote()
    assert await replying.quiet(app, at_most_s=0) is True               # the answer to what was written does not wait for itself
    assert await replying.quiet(app, at_most_s=0, typed=True) is False


def test_who_said_what_is_taken_from_the_turns():
    talk = [{"role": "user", "content": "Can a long walk help?"}, {"role": "assistant", "content": "A walk is shorter than a worry."},
            {"role": "user", "content": "I say a long walk is like a good meeting: you have to show up."}, {"role": "assistant", "content": "True. Shoes first."}]
    theirs, ours = one.from_here("What did I say about a long walk?", talk), one.from_here("And what was your view on the walk?", talk)
    assert "you have to show up" in theirs and "shorter than a worry" not in theirs and "as their words" in theirs
    assert "shorter than a worry" in ours and "show up" not in ours
    assert one.from_here("Sum up our chat, please.", talk) == one.FROM_HERE


def test_no_do_not_do_that_is_taken_as_it_is_meant_and_a_goodbye_with_a_misheard_name_closes():
    from app.local.voice.host import is_closing

    assert one.outright(ONE_VOX, "No, do not do that.")[0] == ["Okay, I'll leave it as it is."]
    assert one.outright(ONE_VOX, "Don't do that to your back, take a break.") is None
    for goodbye in ("That is all, thanks works.", "Goodbye, Wox.", "That's all, thank you Vox."):
        assert is_closing(goodbye, "hey vox"), goodbye
    for talk in ("That is how it works.", "Is that all it takes?", "My watch works."):
        assert not is_closing(talk, "hey vox"), talk


def test_a_summary_under_way_makes_way_and_is_made_again(monkeypatch):
    from app.local import making_way
    from app.local.voice import replying

    monkeypatch.setattr(replying, "_heard_at", None)
    monkeypatch.setattr(replying, "QUIET_S", 0.0)
    monkeypatch.setattr(making_way, "LOOK_S", 0.01)
    begun = []

    class Large:
        name = "large"

        def stream(self, system, prompt, max_tokens=2048):
            begun.append(prompt)
            yield "one "
            if len(begun) == 1:
                replying.heard()                # somebody says something in the middle of it
            yield "two"

    large = making_way.MakesWay(Large())
    assert large.complete("s", "p") == "one two" and begun == ["p", "p"] and large.name == "large"
    assert "".join(large.stream("s", "q")) == "one two" and begun[-1] == "q" and len(begun) == 3


def test_when_it_is_about_them_what_is_known_of_them_is_asked_for():
    for asked in ("Why would I like it? You know me a little.", "What should I learn from him for the things I am building?", "How does that fit my own career?"):
        assert one._OF_THEM.search(asked), asked
    for other in ("Why do people pray?", "Tell me a joke about managers.", "What time is it?"):
        assert not one._OF_THEM.search(other), other


def test_heavy_work_does_not_begin_while_a_conversation_is_open_however_silent(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import pytest
    from voxscribe.knowledge.llm_stream import ProviderUnavailable

    from app.local import making_way
    from app.local.voice import replying

    monkeypatch.setattr(replying, "_heard_at", None)
    monkeypatch.setattr(replying, "_wrote_at", None)
    monkeypatch.setattr(making_way, "LOOK_S", 0.01)
    sessions = SimpleNamespace(_open={"one": object()})
    app = SimpleNamespace(state=SimpleNamespace(client_sessions=sessions))
    assert replying.conversing(app)
    assert asyncio.run(replying.quiet(app, for_s=0, at_most_s=0, typed=True)) is False
    assert asyncio.run(replying.quiet(app, for_s=0, at_most_s=0)) is True           # light work waits for the silence only, as before
    asked, looks = [], []

    class Large:
        def stream(self, system, prompt, max_tokens=2048):
            asked.append(len(looks))
            yield "done"

    def conversing():
        looks.append(1)
        if len(looks) == 3:
            sessions._open.clear()
        return replying.conversing(app)

    assert making_way.MakesWay(Large(), conversing).complete("s", "p") == "done" and asked == [3]
    gone = making_way.MakesWay(Large(), lambda: True)
    gone.stop()
    with pytest.raises(ProviderUnavailable):
        gone.complete("s", "p")
    assert asked == [3]
