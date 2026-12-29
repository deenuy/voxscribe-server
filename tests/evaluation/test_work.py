"""The evaluators of long work find what is wrong (VOX-WRK-011). Each error here is planted. Invented firms and pages."""
from __future__ import annotations

import copy

import pytest

from app.local.ask.work import blocks as b
from app.local.ask.work import facts, quality
from evals.work import judge
from evals.work.__main__ import fits

SOURCE = {"n": 1, "title": "Hive sensors", "url": "https://hives.example", "site": "hives.example", "text": "The market for hive sensors was $1.2 billion in 2026. Combly raised $14 million."}
SIZE = facts.market(1.2e9, 5, (40, 200), 900) | {"year": "2026", "of": "Hive sensors", "ref": 1}
IDEAS = {"kind": "ideas", "title": "Three ideas", "summary": "For keepers of bees.", "sources": [SOURCE], "checks": {}, "data": {"sources": [SOURCE], "ideas": [{"name": "Hivemind", "line": "Weighs hives.", "problem": "Losses.", "why_you": "You kept bees.", "market": "hive sensors", "size": SIZE}]},
         "blocks": [b.section("In short"), b.text("Combly raised $14 million [1]."), b.tiles(b.tile("$60M", "The part it could serve", estimate=True)), b.text(f"The sum: {SIZE['sum']}"), b.section("Side by side"), b.text("x"), b.section("How we go on"), b.text("x"),
                    b.section("Why I looked things up"), b.text("x")]}
SCREENS = [{"id": "s1", "title": "One", "purpose": "", "parts": [{"type": "actions", "items": [{"text": "Go on", "to": "s2", "done": None}]}]}, {"id": "s2", "title": "Two", "purpose": "", "parts": [{"type": "actions", "items": [{"text": "Back", "to": "s1", "done": None}]}]}]
PROTOTYPE = {"kind": "prototype", "title": "Hivemind", "summary": "", "sources": [], "checks": {}, "data": {}, "blocks": [b.section("The screens"), {"type": "screens", "note": "", "screens": SCREENS}, b.section("What each screen shows"), b.text("x")]}


def test_whole_pages_pass_everything():
    assert all(value == 1 for value, _ in quality.measure([IDEAS, PROTOTYPE]).values())


def _no_such_source(p):
    p[0]["blocks"][1]["text"] = "Combly raised $14 million [4]."


def _another_number(p):
    p[0]["blocks"][1]["text"] = "Combly raised $19 million [1]."


def _estimate_as_fact(p):
    p[0]["blocks"][2]["items"][0]["estimate"] = False


def _no_section(p):
    p[0]["blocks"] = [x for x in p[0]["blocks"] if x.get("title") != "Side by side"]


def _button_to_nowhere(p):
    p[1]["blocks"][1]["screens"][0]["parts"][0]["items"][0]["to"] = "s9"


def _word_of_the_making(p):
    p[1]["blocks"][3]["text"] = "This is a known fact provided in the prompt."


@pytest.mark.parametrize(("break_it", "found_by"), [(_no_such_source, "citations_exist"), (_another_number, "numbers_in_source"), (_estimate_as_fact, "estimates_marked"), (_no_section, "structure"), (_button_to_nowhere, "ways_lead_somewhere"),
                                                    (_word_of_the_making, "says_nothing_of_the_making")])
def test_each_planted_error_is_found(break_it, found_by):
    pages = copy.deepcopy([IDEAS, PROTOTYPE])
    break_it(pages)
    found = quality.measure(pages)
    assert found[found_by][0] < 1 and found[found_by][1]
    assert quality.missed(found, {found_by: 1.0})


def test_ideas_of_another_field_do_not_fit():
    person = {"must": ["hive", "bee"], "never": ["dating"]}
    assert fits(person, [IDEAS]) == 1.0 and fits({"must": ["violin"], "never": []}, [IDEAS]) == 0.0


def test_the_judge_reads_the_page_as_a_reader_does_and_is_compared_with_a_person():
    said = judge.messages(IDEAS, "ideas", "a keeper of bees")[1]["content"]
    assert "Combly raised $14 million" in said and "why_you" not in said
    assert judge.agreement([{"a": 4, "b": 2}], [{"a": 5, "b": 5}]) == 0.5
