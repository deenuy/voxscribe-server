"""One thing or several (app/local/counting.py), and that nobody else decides it by hand."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.local import counting
from app.local.ask.routines import roundup, spoken

APP = Path(__file__).resolve().parents[1] / "app"


@pytest.mark.parametrize(("n", "said"), [(0, "no new roles"), (1, "one new role"), (2, "two new roles"), (10, "ten new roles"), (11, "11 new roles")])
def test_none_one_and_many(n, said):
    assert counting.counted(n, "new role") == said
    assert spoken.counted(n, "roles") == said               # what a routine calls its finds is given in the plural


def test_a_plural_of_its_own():
    assert [counting.form(n, "match", "matches") for n in (0, 1, 2)] == ["matches", "match", "matches"]
    assert counting.counted(0, "", "").strip() == "no"


@pytest.mark.parametrize(("many", "one"), [
    ("roles", "role"), ("job openings", "job opening"), ("companies", "company"), ("matches", "match"), ("boxes", "box"), ("houses", "house"), ("prizes", "prize"),
    ("movies", "movie"), ("people", "person"), ("news", "news"), ("campus", "campus"), ("glass", "glass"), ("role", "role")])
def test_the_word_for_one_of_them(many, one):
    assert counting.alone(many) == one


@pytest.mark.parametrize(("n", "begins"), [(1, "Here is one new company for this morning."), (3, "Here are three new companies for this morning.")])
def test_the_result_of_a_routine_counts_the_same_way(n, begins):
    assert roundup.before(n, "companies", "this morning", old=0, undated=0, days=14).startswith(begins)


def test_nobody_adds_the_s_by_hand():
    """"'s' if n > 1 else ''", "'' if n == 1 else 's'" and "'role' if n == 1 else 'roles'" belong in counting.py."""
    by_hand = re.compile(r"""(['"])s\1 if [^{}]{1,40}? else (['"])\2|(['"])\3 if [^{}]{1,40}? == 1 else (['"])s\4|(['"])([a-z ]+)\5 if [^{}]{1,40}? == 1 else (['"])\6s\7""")
    found = [f"{p.relative_to(APP)}: {line.strip()[:120]}" for p in APP.rglob("*.py") if p.name != "counting.py"
             for line in p.read_text(encoding="utf-8").splitlines() if by_hand.search(line)]
    assert found == []
