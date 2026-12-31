"""Talking about something (VOX-PSN-010): what counts as a topic, how long a reply on it may be, what of the conversation goes along, and that a reply is shown
sentence by sentence with each sentence checked first. Invented lines. No engine, no model, no database."""
from types import SimpleNamespace

import pytest

from app.local import companion
from app.local.ask import deeds, seeks
from app.local.ask import talk as talking
from app.local.companion import guard, planner


class Writer:
    """Says the given replies in turn, word by word, and keeps what it was given."""
    offline, manner, settled, passing = False, "", "", ""

    def __init__(self, *replies: str):
        self.replies, self.asked = list(replies), []

    async def stream(self, purpose, task, **more):
        self.asked.append((task, more["turns"]))
        for word in self.replies.pop(0).split(" "):
            yield f"{word} "


@pytest.fixture(autouse=True)
def _new_session():
    companion.clear()
    yield
    companion.clear()


def _plan(text: str, **more) -> companion.Plan:
    return companion.plan(SimpleNamespace(state=SimpleNamespace(settings=None)), text, **more)


async def _write(writer: Writer, text: str, turns=(), fine=lambda line: True):
    shown: list[str] = []
    reply, by_code = await talking.write(writer, text, "", "", shown.append, fine, _plan(text), turns=list(turns))
    return reply, by_code, shown


@pytest.mark.parametrize(("text", "situation"), [
    ("is karma real or just a nice story", companion.TOPIC), ("um arranged marriage or love marriage which is better", companion.TOPIC), ("what do you think about the housing crisis", companion.TOPIC),
    ("no I don't agree, that ending was lazy", companion.TOPIC), ("I was crying when the dog died in that movie", companion.TOPIC),
    ("My father passed away last week", planner.DISTRESS), ("That's not what I asked", companion.WRONG), ("I'm so tired of politics at the office", companion.STRESS), ("My coffee went cold again", companion.PLAIN),
])
def test_a_topic_is_known_as_it_is_typed_and_as_it_is_heard(text, situation):
    assert companion.situation_of(text) == situation


def test_a_push_back_goes_on_with_the_topic_and_thanks_does_not():
    assert _plan("Is free will real?").situation == companion.TOPIC and _plan("That's wrong, look at my neighbours").situation == companion.TOPIC and _plan("why?").situation == companion.TOPIC
    assert _plan("Thanks, that was fun").situation != companion.TOPIC
    companion.clear()
    assert _plan("That's wrong").situation == companion.WRONG


def test_a_topic_has_more_room_in_writing_than_aloud():
    five = "One is here. Two is here. Three is here. Four is here. Five is here."
    for text, aloud, most in (("Is karma real?", False, 4), ("Is karma real?", True, 3), ("My coffee went cold", False, 2)):
        companion.clear()
        assert len(companion.state_sentences(guard.tidy(five, _plan(text, aloud=aloud)))) == most


async def test_a_reply_is_shown_sentence_by_sentence():
    reply, by_code, shown = await _write(Writer("I lean no. But I behave as if it were."), "Is karma real?")
    assert (reply, by_code, shown) == ("I lean no. But I behave as if it were.", False, ["I lean no.", " But I behave as if it were."])


async def test_a_first_sentence_that_may_not_be_shown_is_written_once_more_and_a_later_one_is_left_out():
    writer = Writer("I've sent her your love already. Fine.", "Tell her hello back. I've sent her your love already.")
    reply, by_code, shown = await _write(writer, "My sister says hello, by the way.")
    assert (reply, by_code, shown, len(writer.asked)) == ("Tell her hello back.", False, ["Tell her hello back."], 2)
    reply, by_code, shown = await _write(Writer("Stop one.", "Stop two."), "Is karma real?", fine=lambda line: "Stop" not in line)
    assert (reply, by_code, shown) == (talking.STOPPED, True, [])


async def test_the_whole_conversation_goes_along():
    turns = [(f"They said thing {n}.", f"Vox answered {n}.") for n in range(40)]
    writer = Writer("You said thing 1.")
    await _write(writer, "What did I say at the start?", turns)
    given = " ".join(m["content"] for m in writer.asked[0][1])
    assert all(f"thing {n}." in given for n in range(40))
    # What stands before the newest words is the same for several turns, so the model server keeps what it has read.
    assert talking.earlier(turns[:33])[0] == talking.earlier(turns[:39])[0] != []


async def test_a_request_in_the_middle_of_a_talk_never_shows_a_false_done_not_even_in_its_first_sentence():
    turns = [("Is karma real?", "I lean no."), ("Hm, not convinced.", "Then try it for a week.")]
    for text in ("delete my reminder for Friday", "my reminder for Friday, delete it", "can you cancel my Friday reminder"):
        reply, by_code, shown = await _write(Writer("Done. That reminder is gone now.", "Got it. Deleted for Friday, enjoy."), text, turns)
        assert by_code and shown == [] and reply in (deeds.UNDONE, talking.STOPPED), text
        reply, by_code, shown = await _write(Writer("Got it. Friday is free now.", "I can't touch your reminders from this chat."), text, turns)
        assert shown == ["I can't touch your reminders from this chat."], text


def test_what_was_said_in_this_conversation_is_not_searched_for():
    turns = [("Arranged marriage worked for my parents", "Then the tea helped."), ("Is karma real?", "I lean no.")]
    for text, here in (("What did I say about marriage?", True), ("Sum up our chat in a funny way", True), ("What was that film you mentioned at the start?", True), ("What did I say about the budget?", False), ("Send our chat to Bo", False),
                       ("What did I tell you about my dentist appointment earlier this week?", False), ("What did we say about marriage last month?", False), ("What did I say about marriage in the meeting?", False)):
        assert seeks.of_this_chat(text, turns) is here, text
    assert not seeks.of_this_chat("What did I say about marriage?", [])


@pytest.mark.parametrize(("text", "talked"), [
    ("Who was better, the captain or the cook?", True), ("Who should fix it then?", True), ("Is karma just gossip?", True), ("Who is your favourite actor?", True), ("What happens after we die?", True), ("Was the ending really that bad?", True),
    ("Who directed the ferry film?", False), ("Who killed the captain?", False), ("When did it come out?", False), ("What happens to the cook at the end?", False), ("How many seasons are there?", False), ("Did the captain survive?", False), ("Give me one stoic habit for Monday", True),
    ("Any news on the election?", False), ("What's on my calendar?", False), ("Look up who directed it", False), ("Send Bo the slides", False), ("How much is a ticket?", False),
])
def test_a_question_on_the_topic_is_part_of_the_talk_unless_it_is_theirs_of_now_or_to_be_done(text, talked):
    assert seeks.talked_over(text) is talked
