"""The templates of the opener and the closer (VOX-PSN-006): fixed, checked for digits, times, promises and names. Invented words only."""
from __future__ import annotations

import re

from app.local.personal_style import warmth, words

KINDS = sorted(warmth.OPENERS)
ALL = [t for lines in (*warmth.OPENERS.values(), *warmth.CLOSERS.values()) for t in lines]
PROMISE = re.compile(r"\b(?:saved|done|sent|booked|added|reminded|I'll tell|I will tell|I'll remember)\b", re.I)
DIGIT_OR_TIME = re.compile(r"\d|[$€£%]|\b(?:am|pm|noon|midnight|today|tomorrow)\b", re.I)


def test_no_template_holds_a_digit_a_time_or_an_amount():
    assert [t for t in ALL if DIGIT_OR_TIME.search(t)] == []


def test_no_template_says_that_something_was_saved_or_done():
    assert [t for t in ALL if PROMISE.search(t)] == []


def test_every_kind_has_four_different_templates_and_no_template_is_shared_between_kinds():
    for lines in (*warmth.OPENERS.values(), *warmth.CLOSERS.values()):
        assert len(lines) == 4 and len(set(lines)) == 4
    assert len(set(ALL)) == len(ALL)


def test_a_template_is_not_repeated_within_three_turns():
    for kind in KINDS:
        for turn in range(12):
            assert len({warmth.opener(kind, turn + step) for step in range(4)}) == 4
    for kind in warmth.CLOSERS:
        for turn in range(12):
            assert len({warmth.closer(kind, turn + step) for step in range(4)}) == 4


def test_the_name_is_said_at_most_once_and_only_when_it_is_given():
    line = warmth.opener("lookup", 0, "Mara")
    assert line.count("Mara") == 1 and ", Mara" in line
    for kind in KINDS:
        for turn in range(4):
            bare = warmth.opener(kind, turn)
            assert "Mara" not in bare and "{" not in bare and ", ." not in bare and " ," not in bare


def test_a_closer_never_takes_or_holds_a_name():
    assert all("{" not in t for lines in warmth.CLOSERS.values() for t in lines)
    assert all("Mara" not in warmth.closer(kind, turn) for kind in warmth.CLOSERS for turn in range(4))


def test_text_that_is_not_a_name_is_left_out():
    assert warmth.clean_name("Mara2") == "" and warmth.clean_name("Ann-Marie") == "Ann-Marie"
    assert warmth.clean_name("Dear Sir, call me 911") == ""
    assert len(warmth.clean_name("M" * 60)) == warmth.NAME_CHARS


def test_an_unknown_kind_says_nothing():
    assert warmth.opener("nothing-of-ours", 0, "Mara") == "" and warmth.closer("nothing-of-ours", 0) == ""


def test_the_greetings_are_no_instruction_for_a_model():
    plain = words.for_text(words.Style(manner="Short answers, please."), "")
    greeted = words.for_text(words.Style(manner="Short answers, please.", greetings="warm", preferred_name="Mara", speak_while_working=True), "")
    assert plain == greeted and plain != ""
    assert words.Style(greetings="warm", preferred_name="Mara").chosen is False
