"""A request to do something that nothing here carries out is told so by code, at once, and its words are searched nowhere (VOX-PSN-010).
Invented people and things."""
from __future__ import annotations

import pytest

from app.local.ask import reasons, seeks
from tests.ask.conftest import Script, asked

pytestmark = pytest.mark.usefixtures("a_model_plans")


@pytest.mark.parametrize(("kind", "text"), [
    (seeks.TO_OTHERS, "Send Dana the slides from yesterday."), (seeks.TO_OTHERS, "Forward the receipt to the accounts desk."), (seeks.TO_OTHERS, "can you share the route with Ada"),
    (seeks.TO_OTHERS, "Call the plumber and ask for a quote."), (seeks.TO_OTHERS, "Invite Bo to the tasting on Monday."), (seeks.TO_OTHERS, "Pay the water bill today."),
    (seeks.TO_OTHERS, "Alright, text Ada that the ferry is late."), (seeks.ON_THEIRS, "Delete the note about the ferry."), (seeks.ON_THEIRS, "Cancel the picnic on Sunday."),
    (seeks.ON_THEIRS, "Rename the folder Attic to Loft."), (seeks.ON_THEIRS, "Mark the visa task as done."), (seeks.ON_THEIRS, "Archive all newsletters from last month."),
    (seeks.ON_THEIRS, "Move my haircut to Friday."),
    (seeks.TO_OTHERS, "Text mum that the ferry is late."),
    # In doubt: it may be done to a text, or it speaks of a thing of theirs with a verb that no list knows. What is kept may be searched, the web not.
    (seeks.IN_DOUBT, "Delete the second paragraph of the draft"), (seeks.IN_DOUBT, "Change the wording: we would be glad to come"), (seeks.IN_DOUBT, "Hide the birthday list from the shared folder."),
    # What makes something new, what is given to the person, what is said to Vox, and a question, go on as they did.
    ("", "Book a table for two at eight tonight."), ("", "Order more candles."), ("", "Create a plan for the week"), ("", "Make a packing list for Lisbon"), ("", "Add rye bread for the weekend"),
    ("", "Send me the forecast for the weekend"), ("", "Share your thoughts on tiny houses"), ("", "What is a tide table?"), ("", "Which of my notes mention the ferry?"), ("", "Stop it."), ("", "Call you later"),
    ("", "I sent the report this morning."), ("", "Tell me a joke"),
])
def test_what_kind_of_request_it_is(kind, text):
    assert seeks.deed(text) == kind


@pytest.mark.parametrize("text", ["Send Dana the slides from yesterday.", "Forward the receipt to the accounts desk.", "Call the plumber and ask for a quote.", "Rename the folder Attic to Loft.",
                                  "Archive all newsletters from last month."])
async def test_a_request_that_nothing_here_carries_out_gets_one_sentence_no_model_and_no_search(running, text):
    models = Script(None)
    result, events = await asked(running[0], text, models, web=True)
    assert result["answer"] == "" and [n["code"] for n in result["notices"]] == ["only_reads"] and result["notices"][0]["text"] == reasons.ONLY_READS
    assert models.sees == [] and result["sources"] == [] and not any(s.get("tool") for s in result["steps"])      # nothing was planned by a model, and no tool was asked: not what is kept, not the web
