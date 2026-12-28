"""What counts as a promise, and what must not (VOX-AGT-015 items 2 to 5, VOX-AGT-016 item 9)."""
from __future__ import annotations

from datetime import date

import pytest

from app.local.chief_of_staff import words
from app.local.chief_of_staff.commitments import I_OWE, OWED_TO_ME
from tests.chief_of_staff.helpers import NOW, TZ

FRIDAY = date(2027, 1, 1)


@pytest.mark.parametrize("said,expected", [
    ("I promised Sam I would send the slides by Friday", (I_OWE, "Sam", "send the slides", FRIDAY)),
    ("i promised sam i'd send the slides by friday.", (I_OWE, "Sam", "send the slides", FRIDAY)),
    ("I promised Sam yesterday that I’d call him", (I_OWE, "Sam", "call him", None)),
    ("I promised my sister I'd bring the cake on Saturday", (I_OWE, "my sister", "bring the cake", date(2027, 1, 2))),
    ("I promised to call mum tomorrow", (I_OWE, None, "call mum", date(2026, 12, 29))),
    ("I told Sam I'd review his draft tonight", (I_OWE, "Sam", "review his draft", date(2026, 12, 28))),
    ("I owe Sam the slides", (I_OWE, "Sam", "the slides", None)),
    ("Hey Vox, remember that I owe Dana Cole the ladder, please", (I_OWE, "Dana Cole", "the ladder", None)),
    ("I owe sam twenty dollars", (I_OWE, "Sam", "twenty dollars", None)),
    ("Remind me to follow up with Sam", (I_OWE, "Sam", "follow up", None)),
    ("remind me to follow up with Sam about the budget on Friday", (I_OWE, "Sam", "follow up about the budget", FRIDAY)),
    ("Sam owes me the contract by next Friday", (OWED_TO_ME, "Sam", "the contract", FRIDAY)),
    ("Priya promised she'd send the photos by the end of the week", (OWED_TO_ME, "Priya", "send the photos", date(2027, 1, 3))),
    ("I'm waiting for the contract from Sam", (OWED_TO_ME, "Sam", "the contract", None)),
    ("I'm still waiting on Priya to sign the lease", (OWED_TO_ME, "Priya", "sign the lease", None)),
    # A day that is part of the thing is not when it is due, and one that cannot be read is not claimed.
    ("I promised Sam the Friday report", (I_OWE, "Sam", "the Friday report", None)),
    ("I promised Leo I'd prepare for Friday", (I_OWE, "Leo", "prepare for Friday", None)),
    ("I promised Leo the plans by sometime soon", (I_OWE, "Leo", "the plans by sometime soon", None)),
])
def test_a_promise_in_the_persons_own_words(said, expected):
    found = words.promise(said, now=NOW, tz=TZ)
    assert found is not None and (found.direction, found.person, found.what, found.due_on) == expected


@pytest.mark.parametrize("said", [
    "Did I promise Sam anything?", "What did I promise Sam", "Who owes me money",
    "I never promised Sam the slides", "I didn't promise Sam the slides", "I don't owe Sam the slides",
    "If I promised Sam the slides, I would send them", "I might have promised Sam the slides",
    "Unless Sam owes me the slides", "She said I promised Sam the slides", "Dana told me Sam owes her the slides",
    "I owe you one", "I owe Sam an apology", "I owe Sam a favour", "I owe Sam a lot", "I promised you I'd rest",
    "I promised Sam I'd call and I did", "I promised Sam the slides but I already sent them",
    "I'm waiting for the bus", "I told Sam I'd be late", "I told Sam I'd love to", "Nobody owes me anything",
    "He owes me the contract", "The promise I made was silly", "I follow football", "", "   ",
])
def test_what_is_not_a_promise(said):
    assert words.promise(said, now=NOW, tz=TZ) is None


@pytest.mark.parametrize("said", ["Remind me to follow up with Sam tomorrow at nine", "Remind me to call the dentist"])
def test_a_time_to_be_reminded_at_is_the_reminder_dialogs(said):
    assert words.promise(said, now=NOW, tz=TZ) is None


@pytest.mark.parametrize("said,kind", [
    ("What's my brief?", "day"), ("Hey Vox, give me my morning brief please", "day"), ("Brief me", "day"),
    ("weekly review", "week"), ("Could you do my weekly review", "week"),
    ("Give me a brief history of time", None), ("Keep it brief", None), ("What's the brief from the client", None),
])
def test_asking_for_a_brief(said, kind):
    assert words.asks_brief(said) == kind


@pytest.mark.parametrize("said,expected", [
    ("What did I promise Sam?", (I_OWE, "Sam")), ("what have I promised", (I_OWE, None)), ("What do I owe?", (I_OWE, None)),
    ("What am I waiting for?", (OWED_TO_ME, None)), ("Who owes me what", (OWED_TO_ME, None)),
    ("what does Dana Cole owe me", (OWED_TO_ME, "Dana Cole")), ("What did Priya promise me?", (OWED_TO_ME, "Priya")),
    ("What did I say", None), ("What are you waiting for", None),
])
def test_asking_for_commitments(said, expected):
    assert words.asks_commitments(said) == expected


@pytest.mark.parametrize("said,which", [
    ("Mark that done", ""), ("mark it as done please", ""), ("check that off", ""),
    ("Mark the slides for Sam as done", "the slides for Sam"), ("Mark my words", None), ("Are you done", None),
    ("Mark the reminder as done", None),
])
def test_saying_that_one_is_done(said, which):
    assert words.says_done(said) == which
