"""One thing or several: the only place that decides between "role" and "roles" (VOX-NTF). Pure.

    form(n, "role")                     "role" for one, "roles" for none and for many
    counted(n, "new role")              "no new roles", "one new role", "three new roles", "12 new roles"
    counted(n, "match", "matches")      a plural that is not made with an s is given
    alone("companies")                  "company": for a word that a person or a model chose in the plural, such as what a routine finds

A test keeps every other file from adding the s by hand (tests/test_counting.py).
"""
from __future__ import annotations

NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_ALONE = {"people": "person", "children": "child", "men": "man", "women": "woman", "analyses": "analysis", "lives": "life", "buses": "bus",
          **{f"{x}s": x for x in ("movie", "cookie", "selfie", "cache", "niche", "shoe", "axe")}, **{x: x for x in ("series", "species", "news")}}


def number(n: int) -> str:
    """In words up to ten, and in digits above."""
    return NUMBERS[n] if 0 <= n < len(NUMBERS) else str(n)


def form(n: int, one: str, many: str | None = None) -> str:
    return one if abs(n) == 1 else f"{one}s" if many is None else many


def counted(n: int, one: str, many: str | None = None) -> str:
    return f"{number(n)} {form(n, one, many)}"


def alone(many: str) -> str:
    """The word for one of them. Only the last word changes: "job openings" is "job opening"."""
    before, _, word = many.rpartition(" ")
    low = word.lower()
    if low in _ALONE:
        one = _ALONE[low]
    elif low.endswith("ies") and len(low) > 4:
        one = f"{word[:-3]}y"
    elif low.endswith(("sses", "shes", "ches", "xes", "zzes")):
        one = word[:-2]
    elif low.endswith("s") and not low.endswith(("ss", "us", "is")) and len(low) > 2:
        one = word[:-1]
    else:
        one = word
    return f"{before} {one}".strip()
