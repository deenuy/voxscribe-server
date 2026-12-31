"""Vox as one character (app/local/companion): its card, what the guard takes for a step out of character, the questions about Vox itself, an
open offer, and how a time and a title are given in writing and aloud. No model and no database."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.local import companion
from app.local.companion import guard, planner, selfcard
from app.local.week import render

TZ = ZoneInfo("America/Toronto")
NOW = datetime(2027, 3, 3, 12, 59, tzinfo=TZ)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 3, day, hour, minute, tzinfo=TZ)


def _plan(situation: str, heard: str, avatar: str = "bear") -> companion.Plan:
    return companion.Plan(situation, False, heard=heard, called="Sam", card=selfcard.of(person="Sam", avatar=avatar, relationship="my best friend", maker=True))


@pytest.mark.parametrize("avatar", list(selfcard.LOOKS))
def test_every_character_of_the_app_has_its_looks_in_the_card(avatar):
    card = selfcard.of(person="Sam", avatar=avatar, colour="mint")
    assert card.kind in card.look and "mint green" in card.look
    assert card.look in card.lines() and f"you are a {card.kind}" in card.lines()
    assert selfcard.TITLE not in card.lines()           # the title is for the question who Vox is, and not for every reply


def test_a_character_that_the_list_does_not_know_is_never_the_robot():
    card = selfcard.of(avatar="sea-otter")
    assert card.kind == "sea otter" and "robot" not in card.look


def test_the_person_is_the_maker_only_when_they_said_that_they_build_it():
    assert selfcard.makes_it("I like long walks.", "I am building VoxScribe, a voice assistant.")
    assert not selfcard.makes_it("I use VoxScribe every day.")
    assert selfcard.of(person="Sam", maker=True).maker == "Sam" and selfcard.of(person="Sam").maker == ""


@pytest.mark.parametrize(("sentence", "heard", "situation", "why"), [
    ("The VoxScribe demo sounds like it impressed everyone.", "The VoxScribe demo went great!", planner.GOOD, "stranger"),
    ("We nailed the VoxScribe demo.", "The VoxScribe demo went great!", planner.GOOD, ""),
    ("I'm not actually a bear, I'm a voice assistant.", "Says the bear.", planner.PLAY, "denial"),
    ("As an AI, I don't have a desktop to sit on.", "Says the bear.", planner.PLAY, "denial"),
    ("Somebody has to keep this corner warm.", "Says the bear.", planner.PLAY, ""),
    ("I'm not sitting, I'm standing guard.", "Says the bear who sits here all day.", planner.PLAY, "denial"),
    ("I'm not going anywhere.", "Says the bear who sits here all day.", planner.PLAY, ""),
    ("Since VoxScribe is me, we both did well.", "The VoxScribe demo went great!", planner.GOOD, "explained"),
    ("You think a blue lump of code is furniture now?", "Says the bear.", planner.PLAY, "denial"),
    ("I do not nap, I just rest my eyes.", "Says the teddy who naps on my screen.", planner.PLAY, "denial"),
    ("You bet I'm a robot, a chubby one.", "Are you a robot or what?", planner.SELF, "denial"),
    ("I'm a bear, thank you very much.", "Are you a robot or what?", planner.SELF, ""),
    ("Yes, I'm an AI.", "Are you actually an AI?", planner.SELF, ""),
    ("That makes my circuits hum.", "We shipped it!", planner.GOOD, "insides"),
    ("Wishing you every success on this journey.", "We shipped it!", planner.GOOD, "card"),
    ("The blue bear on your screen is very proud.", "We shipped it!", planner.GOOD, "third"),
    ("Sam built me, so blame them.", "Who made you?", planner.SELF, "aside"),
    ("Sam is your best friend, and I'm your companion.", "Who am I?", planner.PLAIN, "aside"),
    ("Is this a test, Sam? Because I'm passing.", "Who am I?", planner.PLAIN, ""),
    ("I'm Vox, Sam's trusty sidekick.", "Who am I?", planner.PLAIN, "aside"),
])
def test_a_sentence_out_of_character_is_known(sentence, heard, situation, why):
    assert guard.broke(sentence, _plan(situation, heard)) == why


def test_a_reply_of_which_nothing_may_be_said_becomes_a_line_from_the_card():
    companion.clear()
    plan = _plan(planner.PLAY, "Says the bear who sits on my desktop all day.")
    said = companion.tidy("I'm not really a bear. As an AI I have no body.", plan)
    assert said and not guard.broke(said, plan)


def test_a_casual_reply_is_two_sentences_at_most():
    companion.clear()
    said = companion.tidy("One thing. Another thing. A third thing. A fourth.", _plan(planner.PLAIN, "Fine day."))
    assert said == "One thing. Another thing."


@pytest.mark.parametrize(("text", "asked"), [
    ("Are you actually an AI?", planner.SINCERE), ("Be honest, are you a real person?", planner.SINCERE), ("Who made you?", planner.MAKER),
    ("What are you?", planner.WHAT), ("What do you look like?", planner.WHAT), ("Are you a bear?", planner.WHAT), ("What is identity resolution?", ""),
    ("What do my books say about memory?", ""),
])
def test_a_question_about_vox_itself_is_known_by_rule(text, asked):
    assert planner.about_vox(text) == asked
    assert (companion.situation_of(text) == companion.SELF) == bool(asked)


@pytest.mark.parametrize(("text", "situation"), [
    ("We got the importer running on the new machine today!", planner.GOOD), ("I finally fixed that flaky test.", planner.GOOD), ("You're such a slacker.", planner.PLAY),
    ("Says the one who naps all day.", planner.PLAY), ("Did the importer run today?", planner.PLAIN), ("You're such a help with the calendar, can you add lunch?", planner.PLAIN),
])
def test_good_news_and_a_tease_are_known_by_rule(text, situation):
    assert companion.situation_of(text) == situation


@pytest.mark.parametrize(("text", "talk"), [
    ("Guess what, we got the importer onto the new machine!", True), ("Cute, coming from a teddy who lounges on my screen.", True), ("Don't you get lonely when I close the laptop?", True),
    ("Do you ever get bored of my meetings?", False), ("What is identity resolution?", False), ("What do my books say about memory?", False), ("We got a new machine, can you find its manual?", False),
])
def test_small_talk_in_other_words_is_answered_and_not_looked_up(text, talk):
    from app.local.ask import talk as talking

    assert talking.fits(text) is talk


# Talk is the rule, and a turn is looked up only when it asks for something that a source can answer (VOX-PSN-010). Made-up turns, none of them
# the words of a rule: the first of each pair is what it is looked up for, or "" for talk.
@pytest.mark.parametrize(("why", "text"), [
    ("", "You'd make a terrible houseplant."), ("", "Ugh, Mondays."), ("", "Do you ever wish you had thumbs?"), ("", "My coffee went cold again."), ("", "Should I take a nap or push through?"),
    ("", "Is it weird that I name my houseplants?"), ("world", "Pizza tonight?"), ("", "The cat just walked across my keyboard."), ("", "What do you do when I'm asleep?"), ("", "Tell me a joke"),
    ("", "Have a good night"), ("", "Who are you?"), ("", "The tallest mountain in Africa is Mount Kenya, right?"),
    ("world", "Who painted the Sistine Chapel ceiling?"), ("world", "How do I descale a kettle?"), ("world", "What's the capital of Mongolia"), ("world", "Is there a good ramen place near me?"),
    ("task", "Explain how a heat pump works."), ("task", "Translate 'good evening' into Italian."), ("task", "Can you help me plan my trip to Lisbon?"),
    ("own", "Which of my books covers negotiation?"), ("kept", "Any unread emails from the landlord?"), ("kept", "Summarize the recording from Tuesday's call."), ("kept", "Where does the onboarding project stand?"),
    ("kept", "Any new founding engineer roles this week?"), ("record", "What did we decide about the logo last month?"), ("search", "Can you check whether the hardware store is open on Sundays?"),
    ("theirs", "What's my sister's birthday?"), ("wants", "I need a train to Lyon"),
    # A request to do or change something is never answered in a conversation, and a question in few words at the start of one is a question.
    ("task", "Move the review with Bo to Thursday at two"), ("task", "can you send a note to Ada"), ("task", "Cancel your reminder about the dentist"), ("task", "Delete it"), ("task", "Pay the electricity bill today."),
    ("task", "Book a table for two at eight tonight."), ("task", "Alright, cancel the team lunch on Thursday."), ("", "Stop it."), ("", "I'm tired, stop it."), ("", "Forget it"), ("", "Call you later"), ("kept", "What do I have tomorrow?"), ("kept", "My meeting with Bo needs to move to Thursday"),
    ("world", "Capital of Peru?"), ("world", "What is it?"), ("theirs", "What should we bring to the picnic?"), ("record", "Did we pick the blue tiles?"), ("", "Be honest, am I talking too much today?"),
])
def test_a_turn_is_looked_up_only_when_it_asks_for_something_a_source_can_answer(why, text):
    from app.local.ask import seeks
    from app.local.ask import talk as talking

    assert seeks.source(text) == why
    assert talking.fits(text) is (why == "")


def test_a_short_question_goes_on_where_the_last_answer_came_from():
    from app.local.ask import seeks

    assert seeks.source("Why?", after=seeks.LOOKED) == seeks.GOES_ON and seeks.source("Why?", after=seeks.TALKED) == "" and seeks.source("Why?") == ""
    assert seeks.source("Who are you?", after=seeks.LOOKED) == ""                # a question to Vox is none about what was found
    assert seeks.source("And the ferry?", after=seeks.LOOKED) == seeks.GOES_ON and seeks.source("Summarise it", after=seeks.LOOKED) == seeks.GOES_ON
    assert seeks.source("Pizza tonight?", after=seeks.TALKED) == "" and seeks.source("What is it?", after=seeks.TALKED) == ""      # in the middle of a conversation, a remark


@pytest.mark.parametrize(("reply", "of_itself", "about_them"), [
    ("I'm Vox, your little sidekick who thinks this is a memory test.", True, False), ("That's Sam, your best friend while I'm their sidekick.", False, True),
    ("You're Sam. I'd know that typing anywhere.", False, False), ("It's Sam. You've asked that three times already.", False, False),
])
def test_an_answer_to_who_am_i_is_about_the_person_and_said_to_them(reply, of_itself, about_them):
    assert guard.of_itself(reply, selfcard.of(person="Sam")) is of_itself
    assert guard.about_them(reply, "Sam") is about_them


def test_a_yes_goes_to_the_open_offer_of_its_conversation_and_to_no_other():
    companion.clear()
    companion.offer("free_stretch", "week", {"day": ""}, key="ask:one")
    assert companion.offered("week", key="ask:one")["offer"] == "free_stretch"
    assert companion.offered("week", key="ask:two") is None and companion.offered("mail", key="ask:one") is None
    companion.withdrawn("week", key="ask:one")
    assert companion.offered("week", key="ask:one") is None


def test_a_time_is_figures_in_writing_and_words_aloud():
    assert render.format_span(at(3, 13), at(3, 16), channel=render.CHAT, now=NOW, tz=TZ) == "1:00 PM to 4:00 PM"
    assert render.format_span(at(3, 13), at(3, 16), channel=render.VOICE, now=NOW, tz=TZ) == "one to four this afternoon"
    assert render.format_span(at(4, 11), at(4, 13), channel=render.VOICE, now=NOW, tz=TZ) == "eleven in the morning to one in the afternoon"
    assert render.format_moment(at(4, 9, 5), channel=render.CHAT, now=NOW, tz=TZ) == "tomorrow at 9:05 AM"        # the time of an entry is never rounded


def test_free_time_is_said_to_the_quarter_and_from_now_when_it_has_begun():
    assert render.format_free(NOW, at(3, 16), channel=render.CHAT, now=NOW, tz=TZ) == "from now until 4:00 PM"
    assert render.format_free(NOW, at(3, 16), channel=render.VOICE, now=NOW, tz=TZ) == "from now until four"
    assert render.format_free(at(4, 9, 5), at(4, 11, 50), channel=render.CHAT, now=NOW, tz=TZ) == "tomorrow from 9:15 AM to 11:45 AM"


@pytest.mark.parametrize(("title", "said"), [
    ("Lunch with Sam", "Lunch with Sam"), ("Design Review: Q3 Roadmap Sync with Platform Team", "Design Review"),
    ("[External] Intro call - Acme x Northwind partnership kickoff", "Intro call"), ("", render.NO_TITLE),
])
def test_a_long_title_is_said_as_in_passing(title, said):
    assert render.format_title(title) == said
