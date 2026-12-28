"""What an answer looks like on a screen (app/local/cards.py): bounds, the gate, and which address can be opened. Pure."""
from __future__ import annotations

import pytest

from app.local import cards
from app.local.cards import checked, collecting, link, read, show


def no_bad(sentence: str) -> bool:
    return "Bad" not in sentence


def book(title: str = "Notes on Fog", *authors: str) -> cards.Book:
    return cards.Book(title=title, authors=list(authors) or ["Bo Mist"], year=None, pages=12)


def test_every_word_from_outside_is_put_to_the_gate():
    shown = checked(cards.Books(items=[book("Bad fog", "Bad man", "Bo Mist")], note="Bad note."), no_bad)
    assert (shown.items[0].title, shown.items[0].authors, shown.note) == (cards.UNSAYABLE, [cards.UNSAYABLE, "Bo Mist"], "")
    shown = checked(cards.Passages(items=[cards.Passage(title="Fog", section="Bad part", page=3, text="It is grey. Bad words.")]), no_bad)
    assert (shown.items[0].section, shown.items[0].text, shown.items[0].page) == (cards.UNSAYABLE, "", 3)
    shown = checked(cards.Outline(title="Bad", items=[cards.OutlineItem(title="Bad chapter", page=1)]), no_bad)
    assert (shown.title, shown.items[0].title) == (cards.UNSAYABLE, cards.UNSAYABLE)
    shown = checked(cards.Links(items=[link("Bad page", "https://a.test/x", "Bad words.")]), no_bad)
    assert (shown.items[0].title, shown.items[0].text, shown.items[0].url) == (cards.UNSAYABLE, "", "https://a.test/x")
    shown = checked(cards.Checklist(timeZone="UTC", more=False, items=[cards.ChecklistItem(title="Bad", due=None, overdue=False, list="Bad")]), no_bad)
    assert (shown.items[0].title, shown.items[0].list) == (cards.UNSAYABLE, cards.UNSAYABLE)
    assert checked(cards.Value(label="2 + 2", value="4"), lambda _s: False).value == "4"         # the engine's own words


def test_words_and_lists_are_bounded():
    assert len(book("x" * 1000).title) == cards.TITLE_CHARS
    assert len(cards.Passage(title="Fog", text="x" * 9000).text) == cards.TEXT_CHARS
    for too_many in (lambda: cards.Books(items=[book()] * 31), lambda: cards.Links(items=[link("a", "https://a.test/")] * 6),
                     lambda: cards.Outline(title="Fog", items=[cards.OutlineItem(title="a", page=1)] * 61)):
        with pytest.raises(ValueError):
            too_many()


@pytest.mark.parametrize("url", [
    "http://a.test/", "javascript:alert(1)", "https://a.test@evil.test/", "https://localhost/", "https://10.0.0.1/", "https://a.test:8443/", "https:///x",
    "https://a.test/\\evil", "https://a.test/ x", "https://аpple.com/", "file:///etc/passwd", "", "https://[::1]/", "https://a.test:x/"])
def test_an_address_that_is_not_one_to_open_is_on_no_card(url):
    assert link("A page", url) is None
    with pytest.raises(ValueError):
        cards.Link(title="A page", site="a.test", url="http://a.test/")


def test_a_link_says_which_site_it_is():
    found = link("", "https://www.example.test/a?b=1", " words ")
    assert (found.title, found.site, found.text) == ("example.test", "example.test", "words")


def test_trouble_stands_alone():
    with collecting() as found:
        show(cards.Trouble(reasonCode="timeout"))
        show(cards.Trouble(reasonCode="refused"))
        assert [c.reasonCode for c in found] == ["timeout"]
        show(cards.Books(items=[]))
        show(cards.Trouble(reasonCode="late"))
    assert [c.kind for c in found] == ["books"]


def test_a_kept_card_is_read_back_and_anything_else_is_not():
    kept = cards.Weather(place="Halifax", now=4, sky="rain", source="Open-Meteo.com", days=[
        cards.WeatherDay(day="2026-12-28", sky="rain", high=5, low=1, wet=80)])
    assert read(kept.model_dump(mode="json")) == kept
    for wrong in ({"kind": "picture"}, {"kind": "books"}, {}, {"kind": "links", "items": [{"title": "a", "site": "a", "url": "javascript:1"}]}):
        with pytest.raises(ValueError):
            read(wrong)
