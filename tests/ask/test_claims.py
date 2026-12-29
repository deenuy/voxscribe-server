"""What counts as a claim, what can be told without a model, and finding a passage again. The first four tests are
Bookhound's (tests/test_pure.py, Apache License 2.0)."""
from __future__ import annotations

import string

import pytest

from app.local.ask import claims, marks, prompts, reasons, survey, tools
from app.local.ask.claims import split_claims
from app.local.tools.registry import default_registry


def test_claims_and_citation_placement():
    found = split_claims("Fusion adds reciprocal ranks together. [2] It ignores the raw scores [1, 3]. Nobody cited this one here.")
    assert [c["refs"] for c in found] == [[2], [1, 3], []]


def test_claims_in_an_answer_with_layout():
    found = split_claims("""A data race needs two threads and one write [1].

## How to find one in your code
There are two ways to look for it:

1. **ThreadSanitizer** reports the file and line [2]. It slows the program down [3].
2. Read the code, starting at `items[0]` and every lock

| Tool | What it does for you | Cost |
|---|:---:|---|
| Helgrind | finds races while running | slow [4] |

```cpp
int shared[2]; // this is not a claim at all, and [7] is not a citation
```""")
    assert [(c["text"].split()[0], c["refs"]) for c in found] == [("A", [1]), ("ThreadSanitizer", [2]), ("It", [3]), ("Read", []), ("Helgrind,", [4])]


def test_a_formula_is_checked_with_the_sentence_before_it():
    found = split_claims("The loss of one example is defined like this [2]:\n\n$$\nL = -\\sum_i y_i \\log p[i]\n$$\n\nHere $p[i]$ is the predicted chance of a class [3].\n\nIt costs between $5 and $10 to run [1].")
    assert [c["refs"] for c in found] == [[2], [3], [1]]
    assert "\\sum_i" in found[0]["text"] and "p(i)" in found[1]["text"] and "$5 and $10" in found[2]["text"]
    bare = split_claims("The loss of one example is:\n$$L = 1 + 2 + 3$$")
    assert len(bare) == 1 and bare[0]["refs"] == []  # a formula without a source is not passed over in silence
    assert [c["refs"] for c in split_claims("The loss of one example is:\n\\[ L = a + b \\] [4]")] == [[4]]


def test_every_prompt_version_is_complete():
    given = {"plan": {"tools", "unusable"}, "reflect": {"tools", "unusable"}, "offer": {"abilities", "names", "more"}, "web_plan": {"year"}}
    files = list(prompts.HERE.glob("*/*.md"))
    assert {f.parent.name for f in files} == set(prompts.CURRENT)
    for f in files:
        text = f.read_text()
        assert {name for _, name, _, _ in string.Formatter().parse(text) if name is not None} <= given.get(f.parent.name, set()), f
        if f.parent.name != "plan":  # these see text from documents
            assert "as data" in text, f"{f} does not say that the text is data"
    assert prompts.get("plan", tools="{not a value}", unusable="none").count("{not a value}") == 1


# fault d: short sentences were passed over in silence
def test_a_short_sentence_with_a_citation_or_a_number_is_a_claim_and_the_rest_is_counted():
    short: list[str] = []
    found = split_claims("Yes. It opened in 1843. Ada did [2]. Very old. The lamp was lit by hand every evening [1].", short)
    assert [(c["text"], c["refs"]) for c in found] == [("It opened in 1843.", []), ("Ada did.", [2]), ("The lamp was lit by hand every evening.", [1])]
    assert short == ["Yes.", "Very old."]


# fault a: the word in a right answer threw the answer away
@pytest.mark.parametrize("reply", ["NOT_FOUND", " NOT_FOUND.\n", "`NOT_FOUND`", "**NOT_FOUND**"])
def test_the_word_alone_means_no_answer(reply):
    assert claims.found_nothing(reply)


@pytest.mark.parametrize("reply", ["gRPC returns NOT_FOUND when the entity is missing [1].", "NOT_FOUND is code 5 [2].", "", "NOT"])
def test_an_answer_about_the_word_is_an_answer(reply):
    assert not claims.found_nothing(reply)


@pytest.mark.parametrize("reply, answer, gaps", [
    ("A is so [1]. For B: NOT_FOUND", "A is so [1].", ["B"]), ("A is so [1].\n\nThe price: `NOT_FOUND`.", "A is so [1].", ["The price"]),
    ("- A is so [1].\n- The price: NOT_FOUND\n- C is so [2].", "- A is so [1].\n- C is so [2].", ["The price"]), ("A is so [1]. NOT_FOUND", "A is so [1].", []),
    ("The code NOT_FOUND means that it is missing [1].", "The code NOT_FOUND means that it is missing [1].", [])])
def test_a_part_that_was_not_found_is_taken_out_and_named(reply, answer, gaps):
    assert claims.without_marker(reply, a_subject=False) == (answer, gaps)
    assert claims.without_marker(reply, a_subject=True) == (reply, [])


def test_the_word_is_never_shown_while_it_is_written():
    text = "A is so [1]. For B: NOT_FOUND"
    assert all("NOT_" not in claims.showable(text[:n], a_subject=False) and not claims.showable(text[:n], a_subject=False).endswith(" N") for n in range(len(text) + 1))
    assert claims.showable("NOT_FOUND is code 5", a_subject=True) == "NOT_FOUND is code 5" and claims.showable("`NOT_FO", a_subject=True) == ""
    assert claims.showable("Nobody knows", a_subject=False) == "Nobody knows"


def test_near_copies():
    one = "Bind the rope twice around the post, then pull it tight until the boat lies still beside the pier."
    assert claims.near_copy(one, one.upper()) and claims.near_copy(one, one.replace("still", "quiet"))
    assert not claims.near_copy(one, "Fact number 3 about the harbour and its boats.") and not claims.near_copy(one, one + " The keeper of the harbour writes each arrival into a large green book, with the name of the ship and the hour, and signs it.")
    assert claims.better_copy({"title": "Knots 2021"}, {"title": "Knots 2009"}, "q") and claims.better_copy({"title": "Knots, 3rd edition"}, {"title": "Knots, 2nd edition"}, "q")


def test_what_was_cut_off_ends_at_its_last_whole_sentence():
    assert claims.whole_sentences("The bell rang [1]. It was loud. [2] Then the kee") == "The bell rang [1]. It was loud. [2]"
    assert claims.whole_sentences("The bell ra") == ""


@pytest.mark.parametrize("text, wrong", [
    ("You have seven meetings next week.", False), ("You have 8 meetings next week.", True), ("There are two events on Monday.", False),
    ("One event is a party.", False), ("The room is number 9.", False), ("You have no reminders.", True)])
def test_the_entries_of_a_list_are_counted_by_code(text, wrong):
    assert claims.wrong_count(text, [7, 2, 5]) is wrong


def test_a_passage_is_found_again_on_its_page_without_its_text():
    text = "The bell was rung by hand whenever fog hid the lamp from ships at sea"
    mark = marks.marks(text)
    page = f"Page 17\n\nBefore it. {text.replace('whenever', 'whenever' + chr(10))}. After it."
    begin, end = marks.find(page, mark)
    assert page[begin:end].split()[0] == "The" and " ".join(page[begin:end].split()) == f"{text}."
    assert "bell" not in str(mark) and marks.find("Something else entirely, on another page of another book.", mark) is None
    assert marks.marks("too short") is None and marks.find(page, None) is None


def test_every_tool_only_reads_and_is_registered():
    from pathlib import Path

    files = {p.stem for p in Path(tools.__file__).parent.glob("*.py")} - {"__init__", "base"}
    assert files == set(tools.TOOLS), "a tool file is missing from TOOLS, or its name differs from the file"
    registry = default_registry()
    for tool in tools.TOOLS.values():
        for name in tool.records:
            assert registry.get(name).side_effect == "read"


def test_each_reason_has_a_sentence_of_its_own():
    for code in reasons._SAY:
        said = reasons.about("x", "Things", code)
        assert "Things" in said.text and "{" not in said.text and said.code == code
    assert reasons.about("things", "Things", "helper_absent").text == "The Things connector is not configured. You can set it up in Tools."
    assert reasons.about("things", "Things", "never_heard_of", "off").text.startswith("Things is turned off")
    assert reasons.no_connector("Gmail").text == "VoxScribe has no connector for Gmail, so it could not look there."


def test_a_note_that_the_writer_repeats_is_taken_out():
    assert claims.without_note("There were eleven keepers [2].\n\nNothing was found for these parts:\n- Pay for each keeper", ["Pay for each keeper"]) == "There were eleven keepers [2]."
    said = "There were eleven keepers in all [2].\n\nThe provided passages do not contain information regarding what each keeper was paid."
    assert claims.without_note(said, ["pay for each keeper"]) == "There were eleven keepers in all [2]." and claims.without_note(said, []) == said
    kept = "There were eleven keepers [2].\n\nTheir pay:\n- one shilling [1]"
    assert claims.without_note(kept, ["Pay for each keeper"]) == kept


@pytest.mark.parametrize("question, names", [
    ("Who was Mira Tolland and what is in her weather book?", set()), ("What did we learn from things that failed?", set()), ("What is the schedule of the pier project?", set()),
    ("What did the report on the web team say?", set()), ("What's in Things today?", {"things"}), ("What is the weather in Oslo?", {"weather"}), ("Will it rain?", {"weather"}),
    ("What do my books say about fog?", {"book_library"}), ("What's on my calendar next week?", {"apple-calendar-and-reminders"}), ("Search the web for it", {"web_search"})])
def test_a_source_is_named_only_by_words_that_ask_for_it(question, names):
    assert {key for key, words in survey._NAMED.items() if words.search(question)} == names


def test_what_a_model_calls_a_service_has_to_be_named_as_one():
    assert survey.elsewhere("What is the population of the town?", ["population", "Town"]) == []
    assert survey.elsewhere("Who was Mira Tolland, and what is in her book?", ["Mira Tolland"]) == []
    assert survey.elsewhere("Is it in Fastmail or in my Slack?", ["Fastmail", "Slack"]) == ["Slack", "Fastmail"]
