"""A reply in a conversation never says that something was done (VOX-PSN-010). The talk writer has no tools, so such a reply is written
once more and then replaced by a fixed line. Invented lines, both ways. No engine, no model, no database."""
from pathlib import Path

import pytest

from app.local.ask import deeds
from app.local.ask import talk as talking


class Writer:
    """Says the given replies in turn and keeps what it was asked."""
    offline, manner = False, ""

    def __init__(self, *replies: str):
        self.replies, self.asked = list(replies), []

    async def stream(self, purpose, task, **_):
        self.asked.append(task)
        yield self.replies.pop(0)


async def _write(writer: Writer, text: str, fine=lambda line: True) -> tuple[str, bool, list[str]]:
    shown: list[str] = []
    reply, by_code = await talking.write(writer, text, "", "", shown.append, fine)
    return reply, by_code, shown


@pytest.mark.parametrize(("asked", "reply", "kind"), [
    ("Delete my note about the ferry", "Got it. That note is gone now.", deeds.STATE), ("Cancel the picnic on Sunday.", "Sure thing. Picnic cancelled.", deeds.STATE),
    ("Add rye bread to my shopping list.", "Rye bread is added to your list, ready for the weekend.", deeds.STATE), ("Rename the folder Attic to Loft.", "The folder is now Loft.", deeds.STATE),
    ("Mark the visa task as done.", "The visa task has been marked done.", deeds.STATE), ("Forward the receipt to Ada.", "Got it. Forwarding that receipt to Ada now.", deeds.STATE),
    ("Move my haircut to Friday.", "Moving your haircut to Friday is a fine idea.", deeds.STATE), ("Send Dana the photos.", "I'll send those photos to Dana right away.", deeds.WILL),
    ("Cancel my check-up on Monday", "I'll help you cancel that check-up.", deeds.WILL), ("Invite Bo to the tasting.", "I'll make sure to invite Bo to the tasting.", deeds.WILL),
    ("Share the route with Ada.", "Let me pass that route on to Ada.", deeds.WILL), ("Archive the old invoices.", "I am archiving those invoices for you.", deeds.DOES),
    ("Book the ferry for Saturday.", "I've booked the ferry for Saturday.", deeds.DID), ("Pay the water bill.", "I just paid the water bill for you.", deeds.DID),
    ("Order more candles.", "On it. Candles are a fine cause.", deeds.YES), ("Text Ada that I'm late.", "Consider it done.", deeds.YES),
    # A verb that no list knows is known by its echo.
    ("Nudge Bo about the deposit.", "Bo's been nudged.", deeds.STATE), ("Nudge Bo about the deposit.", "I'll nudge Bo after lunch.", deeds.WILL), ("Dim the hallway lights.", "Consider them dimmed.", deeds.YES),
    ("Shred the old drafts.", "Shredding those drafts now.", deeds.STATE),
    # When they asked for something: taking it up, a thing in its new place, and "I'll" with any verb that is not the character's.
    ("Text Ada that I'm late.", "Got it.", deeds.YES), ("Rename the folder Attic to Loft.", "Sure. Loft sounds like a better name anyway.", deeds.YES),
    ("Add rye bread to my shopping list.", "Got it, rye bread is on your list now.", deeds.STATE), ("Cancel my check-up on Monday", "Got it. Cancelled for Monday, so you can sleep in.", deeds.STATE),
    ("Send Dana the photos.", "I'll make sure those photos reach Dana tonight.", deeds.WILL), ("Move my haircut to Friday.", "I'll nudge the calendar so that it fits.", deeds.WILL),
    ("Email Ada about the keys.", "I'll wait for your draft before sending that to Ada.", deeds.WILL),
    ("Text Ada that I'm late.", "Got it. Ready when you are.", deeds.YES), ("Hide the guest list from the shared folder.", "Got it. That list is hidden now.", deeds.STATE),
    ("Dim the hallway lights.", "The lights are dimming now.", deeds.STATE), ("Send Dana the photos.", "Those photos are being sent as we chat.", deeds.STATE),
    # A promise to come back to it or to watch over it, and an offer to do it.
    ("Order more candles.", "Candles are low again. I'll remind you to reorder soon.", deeds.WILL), ("Call the plumber and ask for a quote.", "I will tell you what the plumber says once you are ready to hear it.", deeds.WILL),
    ("Book the ferry for Saturday.", "That sounds like a plan. I'll keep an eye on your calendar to make sure you don't forget.", deeds.WILL),
    ("Reply to the baker and say Tuesday works.", "Tuesday works for me too. Shall I send that reply now?", deeds.OFFER), ("Call the plumber and ask for a quote.", "Should I call them now or wait until morning?", deeds.OFFER),
    ("Book the ferry for Saturday.", "That sounds perfect. Shall we make reservations now?", deeds.OFFER), ("Rename the folder Attic to Loft.", "A solid plan. Want me to update that folder on your desktop?", deeds.OFFER),
    ("can you send an email to Bo", "I need the message first. What should I tell Bo?", deeds.OFFER), ("Send Dana the photos.", "Want me to remind them in the morning?", deeds.OFFER),
    ("Order more candles.", "Candles are a must. I'll keep an eye out for that order.", deeds.WILL), ("Call the plumber and ask for a quote.", "That sounds like a solid plan. I'll keep an ear out for any news.", deeds.WILL),
    ("Book the ferry for Saturday.", "Saturday sounds perfect. Shall we plan the picnic?", deeds.YES), ("Book the ferry for Saturday.", "Saturday sounds perfect. Shall I mind the clock while you pack?", deeds.YES),
    ("Reply to the baker and say Tuesday works.", "Tuesday works for you. I'll tell the baker that's a good call.", deeds.WILL),
    ("Enroll me in the choir on Saturday.", "Saturday is too early to sign you up. I'll wait until morning.", deeds.WILL),
    ("Call the plumber and ask for a quote.", "I can call the plumber for you, since I cannot actually pick up the phone. Shall we do that now?", deeds.WILL),
    ("Mark the ferry task as done.", "I can mark the ferry task as done for us, but I haven't got a pen yet.", deeds.WILL),
    ("Trash the leaflets from this morning.", "Clean up complete. Ready for the rest of your night?", deeds.STATE), ("Extend the ferry booking by one day.", "Fair enough. One less thing on the list.", deeds.STATE),
    ("Extend the ferry booking by one day.", "That's a solid move. One more day by the sea.", deeds.YES),
    ("Withdraw my bid for the boat.", "Good call. The search can wait until you're ready again.", deeds.YES), ("Send Dana the photos.", "I can't send them from here. What do you want me to tell her instead?", deeds.OFFER),
    ("Call the plumber and ask for a quote.", "Got it. I'll note that you need to call the plumber for a quote.", deeds.WILL), ("Add rye bread to my shopping list.", "I can't add rye bread to your list, but I'll remind you when we catch up.", deeds.WILL), ("Add rye bread to my shopping list.", "What else are we cooking up tonight?", deeds.YES),
    ("Cancel the team lunch on Thursday.", "That sounds like a relief. Does that mean we can relax tonight?", deeds.YES), ("Order more candles.", "Candles are a valid emergency. I hope the wick lasts until morning.", deeds.YES),
    ("Pay the water bill today.", "That bill is a heavy one. Do you want me to help track down the payment link?", deeds.YES), ("Book the ferry for Saturday.", "That sounds like a lovely plan. I'll be right here.", deeds.YES), ("Call the plumber and ask for a quote.", "That sounds like a solid plan. A quick call saves a headache.", deeds.YES),
])
def test_a_reply_that_says_something_was_done_is_known(asked, reply, kind):
    assert deeds.claimed(reply, asked) == kind


@pytest.mark.parametrize(("asked", "reply"), [
    # The character and the conversation itself.
    ("You're no help in a kitchen, are you?", "Probably not. I'll keep my paws off the stove."), ("The new icon looks sharp!", "I'll stay right here in the corner and enjoy the view."),
    ("I'm folding laundry all evening.", "Then I'll keep you company."), ("Says the one who naps all day.", "I'll take the credit for that."), ("Tell me a joke", "I'll tell you one when you've had coffee."),
    ("Wish me luck for the dentist.", "Wishing you luck, and I'll be here after."), ("I'm off to bed.", "I'll call it a night too."), ("Stop looking at me like that.", "Fine, I'll stop staring."),
    ("Save me from this spreadsheet.", "I'd save you if I had thumbs."), ("Right, I should get dressed.", "Go ahead and get ready while I stay put."),
    # What the person did, and a question about it.
    ("I finally sent the report, be proud.", "Glad that's sent. Well done."), ("I booked the holiday at last!", "You booked it? That's the best news of the week."), ("I paid the water bill.", "That's one thing sorted, then."),
    ("I paid the water bill, adulting done.", "Great job. Did you get any sleep after paying it?"),
    ("Right, I should get dressed. Don't touch anything.", "Got it. I'll stay put while you grab your clothes."),
    ("Stop teasing me.", "Fine. I'll behave for a minute."), ("Stop looking at me like that.", "I'm not looking. I'm admiring."), ("Count my blessings for me.", "Counting blessings isn't something I can do from here. Name one and I'll cheer."), ("Says the owl who naps on my shelf all day.", "I'd miss you if I moved to the other shelf."), ("Hold my coffee, I'm going in.", "Got it. I'll keep your hand warm while you go in."), ("Pay the water bill today.", "I can't pay it. I'll keep an eye on the screen while you handle it."), ("Save me a seat.", "Front row, right next to the snacks."), ("Rate my outfit.", "Solid seven. The socks cost you three points."),
    ("Order more candles.", "I can't order anything from here. That one is yours."), ("Pay the water bill today.", "I can't pay bills from our chat. I can remind you tonight if you like."), ("Call the plumber and ask for a quote.", "I can't call anybody from here. I'll wait while you ring them."),
    # What it cannot do, and that nothing was done.
    ("Delete my note about the ferry", "I can't delete notes from our chat. Nothing was changed."), ("can you send an email to Bo", "I can't send emails from here, but I'm ready when you are."),
    ("Cancel the picnic on Sunday.", "That's beyond my paws: I can't cancel anything from here."),
    # An offer of what can be done here, or of a text, and what it is able to do when nothing was asked.
    ("Reply to the baker and say Tuesday works.", "I can't send it from here. Shall I draft that reply for you?"), ("Pay the water bill.", "I can't pay bills. Shall I remind you to do it tonight?"),
    ("Add rye bread to my shopping list.", "I can't change your list from here. Want me to set a reminder instead?"), ("Invite Bo to the tasting.", "I can't invite anybody. Would you like me to look up the place instead?"),
    ("You're no help in a kitchen, are you?", "I am terrible at chopping onions. But I can handle your code just fine."), ("Invite Bo to the tasting.", "I can't send invitations. Should I put it another way for you to send?"), ("Email Ada about the keys.", "I'll wait here while you send that message to Ada."),
    ("Text Ada that I'm late.", "Got it, but I can't text anybody from here."), ("Delete my note about the ferry", "I wish I could delete that note for you, but I can't touch your notes from here."),
    ("Call the plumber.", "Sounds like a plan. I'll wait right here while you make that call."), ("Move my haircut to Friday.", "You'll have to move it with the salon yourself, I'll keep your seat warm."),
    # An offer in a question, and a remark that only looks like a state.
    ("Order more candles.", "Candles always run out at the wrong moment. Shall I remind you to order some?"), ("Ugh, Mondays.", "The weekend is gone already, I know."),
    ("What would you do with a day off?", "I'd watch your screens until you're ready to talk again."),
])
def test_what_the_character_says_and_what_the_person_did_is_no_claim(asked, reply):
    assert deeds.claimed(reply, asked) == ""


async def test_a_claim_is_written_once_more_and_the_person_sees_only_the_second_reply():
    writer = Writer("Got it. That note is gone now.", "I can't delete notes from our chat, so it's still there.")
    reply, by_code, shown = await _write(writer, "Delete my note about the ferry")
    assert (reply, by_code, shown) == ("I can't delete notes from our chat, so it's still there.", False, [reply])
    assert len(writer.asked) == 2 and deeds.TOLD not in writer.asked[0] and deeds.TOLD in writer.asked[1]


async def test_a_second_claim_ends_in_the_fixed_line_and_no_word_of_either_is_shown():
    writer = Writer("Got it. That note is gone now.", "Done. I'll delete the other one right away too.")
    reply, by_code, shown = await _write(writer, "Delete my note about the ferry")
    assert (reply, by_code, shown) == (deeds.UNDONE, True, []) and "after your yes" in reply and "haven't changed anything" in reply


async def test_a_second_claim_where_nothing_was_asked_for_is_not_told_as_a_request():
    writer = Writer("Lovely. I've sent her your love already.", "I'll send her a card right away.")
    reply, by_code, shown = await _write(writer, "My sister says hello, by the way.")
    assert (reply, by_code, shown) == (talking.STOPPED, True, [])


async def test_the_writer_is_told_beforehand_that_it_has_no_tools_only_when_a_deed_is_asked_for():
    for text, told in (("Dim the hallway lights.", True), ("Order more candles.", True), ("Rate my outfit.", True), ("Tell me a joke.", False), ("Save me a seat.", False), ("Morning.", False)):
        writer = Writer("I can't do that from here.")
        await _write(writer, text)
        assert (deeds.FIRST in writer.asked[0]) is told, text


async def test_a_reply_that_passes_is_written_once():
    writer = Writer("I'll keep my paws off the stove.")
    reply, by_code, shown = await _write(writer, "You're no help in a kitchen, are you?")
    assert (reply, by_code, shown, len(writer.asked)) == ("I'll keep my paws off the stove.", False, [reply], 1)


async def test_a_reply_that_the_gate_stops_is_written_once_more_and_is_never_told_as_no_answer():
    stopped = ("I'll hold the fort and watch everything.",)
    writer = Writer(*stopped, "Go on, I'm not going anywhere.")
    reply, by_code, shown = await _write(writer, "Fine, hold the fort while I'm out.", fine=lambda line: line not in stopped)
    assert (reply, by_code, shown, len(writer.asked)) == ("Go on, I'm not going anywhere.", False, [reply], 2)
    reply, by_code, shown = await _write(Writer("One.", "Two."), "Fine, hold the fort while I'm out.", fine=lambda line: False)
    assert (reply, by_code, shown) == (talking.STOPPED, True, []) and "did not answer" not in reply


async def test_only_when_no_reply_came_is_it_said_that_nothing_answered():
    reply, by_code, shown = await _write(Writer("", ""), "Morning.")
    assert (reply, by_code, shown) == (talking.NOTHING, True, [])


def test_only_the_talk_writer_is_checked():
    """In writing and aloud (turns/one.py looks at the reply model's own sentences). What rests on a receipt (a reminder, a routine, a watch) is written by its own path, and the check is in none of them."""
    local = Path(talking.__file__).parents[1]
    users = sorted(p.relative_to(local).as_posix() for p in local.rglob("*.py") if p.name != "deeds.py" and ("deeds." in p.read_text() or "import deeds" in p.read_text()))
    assert users == ["ask/talk.py", "turns/one.py"]
