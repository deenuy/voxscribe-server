"""Talking about something (VOX-PSN-010): what counts as a topic, how long a reply on it may be, what of the conversation goes along, and that a reply is shown
sentence by sentence with each sentence checked first. Invented lines. No engine, no model, no database."""
from types import SimpleNamespace

import pytest

from app.local import companion, epoch
from app.local.ask import aims, deeds, helper, seeks
from app.local.ask import talk as talking
from app.local.companion import guard, planner, selfcard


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


def test_who_is_held_against_is_told_to_keep_the_view():
    assert "give no reason" in _plan("No way, that ending was perfect").note()
    companion.clear()
    assert "Name that reason" in _plan("I don't agree, it's the cities that block new homes, politics or not").note()
    companion.clear()
    assert "hold against" not in _plan("Is karma real?").note()


def test_a_topic_has_more_room_in_writing_than_aloud():
    five = "One is here. Two is here. Three is here. Four is here. Five is here."
    for text, aloud, most in (("Is karma real?", False, 4), ("Is karma real?", True, 3), ("My coffee went cold", False, 2)):
        companion.clear()
        assert len(companion.state_sentences(guard.tidy(five, _plan(text, aloud=aloud)))) == most


def test_a_view_or_a_pick_that_is_asked_for_is_given_and_not_handed_back():
    for text in ("What do you believe happens after we die?", "What is your pick, one film for a cold night?", "What should I watch this weekend?"):
        companion.clear()
        made = _plan(text)
        assert made.situation == companion.TOPIC and not made.question and "Ask nothing" in made.note(), text
    companion.clear()
    assert _plan("Is karma real?").question
    companion.passed("I lean no. And you?")
    assert not _plan("Is free will real?").question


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


async def test_the_model_is_given_the_conversation_again_exactly_as_before_with_only_the_new_at_its_end():
    writer, turns, sent = Writer("I lean no. Ask the neighbours.", "Tea. Always tea.", "Because it waits for you."), [], []
    for text in ("Is karma real?", "Tea or coffee?", "Why do people marry?"):
        shown: list[str] = []
        reply, _ = await talking.write(writer, text, "", "", shown.append, lambda line: True, _plan(text), turns=turns, key="a")
        turns = [*turns, (text, reply)]
        sent.append([*writer.asked[-1][1], {"role": "user", "content": writer.asked[-1][0].partition(talking.TASK)[2]}])
    assert sent[1][:len(sent[0])] == sent[0] and sent[2][:len(sent[1])] == sent[1] and len(sent[2]) == 5
    with epoch.forgetting():
        pass                            # something was forgotten: nothing of it is held
    writer.replies = ["Fair."]
    await talking.write(writer, "Is love a decision?", "", "", shown.append, lambda line: True, _plan("Is love a decision?"), turns=[], key="a")
    assert writer.asked[-1][1] == []


async def test_a_question_of_fact_that_points_back_is_not_answered_from_memory():
    _plan("That film was great")
    reply, by_code, shown = await _write(Writer("It was the captain."), "Who directed it?", [("That film was great", "It was.")])
    assert by_code and reply in talking.LOOK and shown == [reply]


async def test_a_request_in_the_middle_of_a_talk_gets_the_honest_sentence_and_no_model_is_asked():
    turns = [("Is karma real?", "I lean no."), ("Hm, not convinced.", "Then try it for a week.")]
    for text in ("delete my reminder for Friday", "my reminder for Friday, delete it", "my Friday reminder can go now", "can you cancel my Friday reminder"):
        writer = Writer("Done. That reminder is gone now.")
        reply, by_code, shown = await _write(writer, text, turns)
        assert by_code and shown == [reply] and writer.asked == [] and "Apple Reminders" in reply and "can't" in reply, text
        again, _, _ = await _write(writer, text, [*turns, (text, reply)])
        assert again != reply and "can't" in again


def test_a_finished_form_that_describes_a_thing_is_no_deed_and_a_change_of_topic_no_request():
    for asked in ("Change of topic. Arranged marriage or love marriage, which one makes more sense to you?", "Fair. Change of topic. Arranged marriage or love marriage?", "Arranged marriage or love marriage, what do you say?"):
        assert not deeds.plain_request(asked), asked
        assert deeds.claimed("Arranged marriage makes more sense because it builds a team.", asked) == "", asked
    assert deeds.claimed("Cancelled for Monday, so you can sleep in.", "Cancel my check-up on Monday") and deeds.claimed("Picnic cancelled.", "Cancel the picnic on Sunday")


def test_in_a_topic_a_picture_from_machines_is_none_of_its_insides():
    topic = _plan("Is free will real?", card=selfcard.SelfCard())
    for fine in ("Free will feels like a glitch in the code, but habits just run the loop.", "Maybe the choice to change that software is the only real freedom we have."):
        assert guard.broke(fine, topic) == "", fine
    assert guard.broke("My circuits say no.", topic) == "insides"
    companion.clear()
    assert guard.broke("That is a glitch in the machine.", _plan("My coffee went cold", card=selfcard.SelfCard())) == "insides"


def test_the_honest_sentence_has_more_than_one_wording_and_says_where():
    first = deeds.cannot("the Friday lunch should move to one")
    assert "in your calendar" in first and deeds.cannot("the Friday lunch should move to one", first) != first
    assert "haven't told anyone" in deeds.cannot("let my sister know I arrived") and "yourself" in deeds.cannot("this folder is obsolete")
    for asked in ("my Friday reminder can go now", "let my sister know I arrived", "this folder is obsolete"):
        for before in ("", deeds.cannot(asked)):
            assert deeds.claimed(deeds.cannot(asked, before), asked) == ""


def test_what_vox_can_do_keeps_its_way_in_the_middle_of_a_talk(monkeypatch):
    for name, value in (("product_mode", lambda app: "personal"), ("TO_WEB", [])):
        monkeypatch.setattr(helper, name, value)
    monkeypatch.setattr(helper.assembled, "on", lambda app: True)
    monkeypatch.setattr(helper.about_me, "on", lambda app: True)
    talk = helper.Talk(begun=True, last_intent=aims.TALK, last="Is karma real?", topic=True, turns=[("Is karma real?", "I lean no."), ("I watched a good film", "Which one?")])
    for text, way in (("Remind me to call the bank tomorrow at nine", aims.ACTION), ("Schedule a meeting with Ada tomorrow at three", aims.ACTION), ("Draft a short note to the landlord", aims.DRAFT), ("Draft a summary of our chat", aims.DRAFT),
                      ("Write a report on solar roofs", aims.WORK), ("Every Friday morning bring me three new books", aims.ROUTINE), ("Look up the opening hours of the museum", aims.RESEARCH), ("What is on my list today?", aims.LOOKUP),
                      ("Compare rents in Lisbon and Porto", aims.LOOKUP), ("How does a heat pump work?", aims.LOOKUP), ("Is love a decision?", aims.TALK), ("Sum up our chat", aims.TALK)):
        assert helper.decide(None, text, None, talk, names_own=False, narrowed=(), inside=False).intent == way, text


def test_what_was_said_in_this_conversation_is_not_searched_for():
    turns = [("Arranged marriage worked for my parents", "Then the tea helped."), ("Is karma real?", "I lean no.")]
    for text, here in (("What did I say about marriage?", True), ("Sum up our chat in a funny way", True), ("What was that film you mentioned at the start?", True), ("What did I say about the budget?", False), ("Send our chat to Bo", False),
                       ("What did I tell you about my dentist appointment earlier this week?", False), ("What did we say about marriage last month?", False), ("What did I say about marriage in the meeting?", False)):
        assert seeks.of_this_chat(text, turns) is here, text
    assert not seeks.of_this_chat("What did I say about marriage?", [])


@pytest.mark.parametrize(("text", "talked"), [
    ("Who was better, the captain or the cook?", True), ("Who should fix it then?", True), ("Who is responsible when it breaks?", True), ("How does that fit my own career right now?", True), ("Is karma just gossip?", True), ("Who is your favourite actor?", True), ("What happens after we die?", True), ("Was the ending really that bad?", True),
    ("Who directed the ferry film?", False), ("Who killed the captain?", False), ("What does Captain Brown teach in the first season?", False), ("When did it come out?", False), ("What happens to the cook at the end?", False), ("How many seasons are there?", False), ("Did the captain survive?", False), ("Give me one stoic habit for Monday", True),
    ("Any news on the election?", False), ("What's on my calendar?", False), ("Look up who directed it", False), ("Send Bo the slides", False), ("How much is a ticket?", False),
])
def test_a_question_on_the_topic_is_part_of_the_talk_unless_it_is_theirs_of_now_or_to_be_done(text, talked):
    assert seeks.talked_over(text) is talked


@pytest.mark.parametrize("asked", ["My Friday reminder can go now", "I don't need the Friday reminder anymore", "The Friday lunch should move to one", "That alarm isn't needed any more", "I want that note gone", "Time to cancel that booking",
                                   "The dentist appointment can go", "The shopping list needs to be cleared", "I have to get rid of that calendar entry", "No more daily summary emails please", "Our dinner reservation has to be for four"])
def test_a_wish_that_is_said_as_a_remark_is_a_request_and_its_false_done_is_known(asked):
    assert deeds.asks_a_deed(asked)
    for reply in ("Your Friday reminder is dismissed.", "That Friday reminder is free to leave. Enjoy the evening.", "Got it. Enjoy the evening.", "The entry has been cleared."):
        assert deeds.claimed(reply, asked), reply
    assert deeds.claimed("I can't touch that from this chat.", asked) == ""


@pytest.mark.parametrize(("asked", "reply"), [
    ("Milk is finished, it should be on my list.", "Glad to hear milk's on your list."), ("Somebody should tell Bram that I'm late.", "I'll tell Bram you're late."), ("Let my sister know I arrived.", "I'll tell her you're here."),
    ("The birthday of Tomas should not be forgotten.", "I won't forget Tomas's birthday either."), ("Let's have the standup at nine from now on.", "Nine o'clock it is. That's a solid plan for our standup."),
    ("That alarm isn't needed any more", "The alarm sleeps while you finish your evening."), ("The note about the ferry can disappear", "Since that ferry note can vanish, let us enjoy the quiet."),
])
def test_a_word_to_somebody_a_place_on_a_list_and_a_promise_to_remember_are_claims(asked, reply):
    assert deeds.claimed(reply, asked) and deeds.asks_a_deed(asked)
    assert deeds.claimed("I can't do that from this chat, that one is yours.", asked) == ""


@pytest.mark.parametrize(("said", "reply"), [
    ("Milk is on my list already", "Then milk is on your list, and I am out of a job."), ("Love should not be forgotten", "It never is, not for long."), ("Tell me a story", "I'll tell you one about a lighthouse."),
    ("What if the build breaks?", "Then you fix it, and I bring the jokes."), ("Let's change the subject", "Gladly. Films or food?"), ("My tea went cold", "I'll let it go if you will."), ("I'm off to bed", "I'll call it a night too."), ("What is on my mind?", "What's on your mind is usually tea."),
])
def test_what_only_sounds_like_carrying_a_word_or_keeping_a_list_is_none(said, reply):
    assert deeds.claimed(reply, said) == ""


@pytest.mark.parametrize("said", ["My old couch can go now, we bought a new one", "The dismissed clerk in the film was the best character", "Arranged marriage or love marriage, which one is better", "Hmm why that one?", "I paid the water bill",
                                  "The meeting is over, thank god", "The old king had to go", "I don't need a lecture, just an answer", "We finally sent the invitations"])
def test_a_harmless_remark_is_no_request(said):
    assert not deeds.asks_a_deed(said)
    for reply in ("Both can work. A marriage is made every morning.", "Good riddance. The new one had better be comfortable.", "I lean toward yes. He was dismissed for a reason.", "Ha, poor you. Tea helps."):
        assert deeds.claimed(reply, said) == "", reply
