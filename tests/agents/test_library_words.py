"""What a person asks of their own books, read by rule (app/local/agents/library/words.py): many wordings, spoken and
typed, and what must never be taken."""
from __future__ import annotations

import pytest

from app.local.agents.library import words
from app.local.agents.library.recent import Recent, known
from app.local.agents.library.words import Ask, read

SEARCH, FOG = "AI-Powered Search", "notes on fog"


def _asked(kind: str, *more, **fields) -> Ask:
    return Ask(kind, *more, **fields)


@pytest.mark.parametrize("said", [
    "What chapters does AI-Powered Search have?", "table of contents of AI-Powered Search", "show me the table of contents of the book AI-Powered Search",
    "which chapters has AI-Powered Search", "tell me what chapters AI-Powered Search has", "How many chapters does the book AI-Powered Search have?",
    "AI-Powered Search chapters", "what are the chapters of AI-Powered Search?", "Hey Vox, could you please list the chapters in AI-Powered Search for me",
    "what chapters there are in AI-Powered Search", "what is in the table of contents of AI-Powered Search", "chapters of \"AI-Powered Search\"",
])
def test_chapters(said):
    assert read(said) == _asked("chapters", SEARCH)


@pytest.mark.parametrize("said", [
    "What is AI-Powered Search about?", "what's the book AI-Powered Search about", "summarize the book AI-Powered Search", "Summarise AI-Powered Search.",
    "give me a short summary of AI-Powered Search please", "tell me about the book AI-Powered Search", "about what is the book AI-Powered Search",
    "I want to know what AI-Powered Search is about", "what does AI-Powered Search cover", "can you sum up the book called AI-Powered Search",
])
def test_what_a_book_is_about(said):
    assert read(said) == _asked("about", SEARCH)


@pytest.mark.parametrize("said, book, first, last", [
    ("Read page 28 of AI-Powered Search", SEARCH, 28, 28), ("read me pages 28 to 30 of AI-Powered Search", SEARCH, 28, 30),
    ("pages 28-30 of AI-Powered Search", SEARCH, 28, 30), ("page twenty eight of notes on fog", FOG, 28, 28),
    ("pages twenty eight to thirty of notes on fog", FOG, 28, 30), ("open AI-Powered Search at page 28", SEARCH, 28, 28),
    ("in the book Dune, read page 3", "Dune", 3, 3), ("what does AI-Powered Search say on page 28", SEARCH, 28, 28),
    ("what is written on page 5 of notes on fog", FOG, 5, 5), ("the last page of notes on fog", FOG, words.LAST_PAGE, words.LAST_PAGE),
    ("read out page one hundred and two from notes on fog", FOG, 102, 102), ("please can you read the page number 7 in the book Dune", "Dune", 7, 7),
    ("I want you to read page 28 out of AI-Powered Search", SEARCH, 28, 28),
    ("can you read for me the page 28 of AI-Powered Search", SEARCH, 28, 28),
])
def test_pages(said, book, first, last):
    assert read(said) == _asked("pages", book, first=first, last=last)


@pytest.mark.parametrize("said, yes", [
    ("Which books do I have by Doug Turnbull?", False), ("books by Doug Turnbull", False), ("do I have any books by Doug Turnbull", True),
    ("show me all books written by Doug Turnbull", False), ("what books of Doug Turnbull do I have", False), ("find books from the author Doug Turnbull", False),
    ("which books by Doug Turnbull do I have", False), ("what did Doug Turnbull write in my library", False), ("have I got anything by Doug Turnbull", True),
    ("what do I have from Doug Turnbull in my library", False), ("find a book by Doug Turnbull in my library", False),
])
def test_the_books_of_an_author(said, yes):
    assert read(said) == _asked("by", subject="Doug Turnbull", yes_no=yes)


@pytest.mark.parametrize("said, book, subject", [
    ("What does AI-Powered Search say about reranking?", SEARCH, "reranking"), ("what says the book Dune about spice", "Dune", "spice"),
    ("does AI-Powered Search mention click models", SEARCH, "click models"), ("how does AI-Powered Search explain learning to rank", SEARCH, "learning to rank"),
    ("search the book Dune for sand worms", "Dune", "sand worms"), ("according to the book Dune, what is spice", "Dune", "what is spice"),
    ("tell me what AI-Powered Search says about reranking. Cite the page.", SEARCH, "reranking"),
    ("which pages of AI-Powered Search talk about reranking", SEARCH, "reranking"),
])
def test_what_one_book_says(said, book, subject):
    assert read(said) == _asked("within", book, subject)


@pytest.mark.parametrize("said, subject, yes", [
    ("do I have a book on leadership", "leadership", True), ("Do I have any books about zorbleflux?", "zorbleflux", True),
    ("do you know if I have a book about bread", "bread", True), ("which books in my library are about search", "search", False),
    ("is there a book about tides in my library", "tides", True), ("find a book about the history of tides in my library", "the history of tides", False),
    ("search my library for books on tides", "tides", False), ("what books on search do I have", "search", False), ("find tides in my library", "tides", False),
    ("in my library, find something about tides", "tides", False), ("do I have a book on a Friday market", "a Friday market", True),
])
def test_books_on_a_subject(said, subject, yes):
    assert read(said) == _asked("find", subject=subject, yes_no=yes)


@pytest.mark.parametrize("said, subject", [
    ("what do my books say about grief?", "grief"), ("what do the books in my library say about grief", "grief"), ("what my books say about grief", "grief"),
    ("What do my books say about how to test an LLM application before release? Cite the page.", "how to test an LLM application before release"),
    ("find passages about grief in my books", "grief"), ("according to my books, what is overfitting", "what is overfitting"),
    ("what is written about grief in my library", "grief"), ("what do my books say about the author of Dune", "the author of Dune"),
    ("do my books say anything about reranking", "reranking"), ("what do I have about reranking in my books", "reranking"),
])
def test_what_the_books_say(said, subject):
    assert read(said) == _asked("passages", subject=subject)


@pytest.mark.parametrize("said, kind, title", [
    ("Who is the author for AI-Powered Search?", "author", SEARCH), ("who is the author of book AI-Powered Search?", "author", SEARCH),
    ("who wrote the book Dune", "author", "Dune"), ("who are the authors of Notes on Fog", "author", "Notes on Fog"), ("by who is the book Dune written", "author", "Dune"),
    ("who wrote \"Dry Rivers\"", "author", "Dry Rivers"), ("Find AI-Powered Search book", "title", SEARCH), ("find AI-Powered Search in my library", "title", SEARCH),
    ("hey vox, find the book called Notes on Fog", "title", "Notes on Fog"), ("can you find me the book Dune", "title", "Dune"),
    ("when was AI-Powered Search published", "year", SEARCH), ("how old is the book Dune", "year", "Dune"), ("how many pages does AI-Powered Search have", "length", SEARCH),
])
def test_one_fact_about_one_book(said, kind, title):
    assert read(said) == _asked(kind, title)


@pytest.mark.parametrize("said, title", [
    ("do I have the book Dune?", "Dune"), ("is AI-Powered Search in my library", SEARCH), ("do I have a copy of the book Dune", "Dune"),
    ("do I have AI-Powered Search in my library", SEARCH)])
def test_do_i_have_is_a_yes_or_no(said, title):
    assert read(said) == _asked("title", title, yes_no=True)


def test_two_facts_at_once_are_both_told():
    assert read("who is the author of AI-Powered Search and when was it published?") == _asked("title", SEARCH)
    assert read("who is the author of Pride and Prejudice") == _asked("author", "Pride and Prejudice")


@pytest.mark.parametrize("said", """read me the news
page Doctor Smith
book a table
what is the capital of France about
What is the capital of France about?
WHAT IS THE CAPITAL OF FRANCE ABOUT
who wrote Hamlet
who wrote Romeo and Juliet
find a book about tides
find a restaurant
find me a good book
who is the president
add an appointment to book a flight
I read a book
what is my next meeting about
what does my calendar say about Friday
what does Sam say about dinner
what does Sam Altman say about AI
what does Doctor John Smith say about my knee
read page 3 of my calendar
read page 2 of the news
do I have a book on Friday
do I have a booking on Friday
do I have anything on Friday
do I have anything about the budget tomorrow
do I have any meetings about the budget
do I have any books due tomorrow
remind me to read page 28 of AI-Powered Search tomorrow
add a reminder to read page 28 of the book Dune
I need to read page 28 of notes on fog tomorrow
schedule a meeting about the book Dune
what is Star Wars about
what is all the fuss about
what is this about
tell me about the Paris Agreement
tell me about World War Two
what is Monday Night Football about
what are the chapters of my life
read me the last page
what is on page one
how long is the drive to Boston
how many pages does the contract have
when was the war
what is the news about Toronto
summarize my day
summarize yesterday's meeting
what books should I read
recommend a book on leadership
I need the papers by Friday
what is on my calendar next Tuesday
find the ferry in my mail
what did I promise Sam
which books are in my library
how many books are in my library
is the internet working in the library
look up the weather in my book
what is in my library
search my library
order a book by Friday""".splitlines())
def test_what_is_not_for_the_library(said):
    assert read(said) is None


# ── just after an answer ─────────────────────────────────────────────────────

BOOK = {"document_id": 52, "title": "Tide-Powered Mills", "authors": ["Ida Weir"], "year": 2024, "doc_type": "book", "page_count": 320, "topics": []}
NEXT = Ask("find", subject="tides", offset=5)
JUST_NOW = Recent(book=BOOK, page=33, more=NEXT, titles=known([BOOK["title"], "Dune"]))


@pytest.mark.parametrize("said, kind, more", [
    ("who wrote it", "author", {}), ("who is the author?", "author", {}), ("and what chapters does it have", "chapters", {}), ("what are its chapters", "chapters", {}),
    ("what is it about", "about", {}), ("what is that book about", "about", {}), ("when was it published", "year", {}), ("how many pages does it have", "length", {}),
    ("read page 28", "pages", {"first": 28, "last": 28}), ("read page 28 of it", "pages", {"first": 28, "last": 28}), ("read me that page", "pages", {"first": 33, "last": 33}),
    ("what does it say about sluices", "within", {"subject": "sluices"}), ("what does the book say about sluices", "within", {"subject": "sluices"}),
])
def test_it_is_the_book_of_the_last_answer(said, kind, more):
    assert read(said, JUST_NOW) == Ask(kind, book="Tide-Powered Mills", document=BOOK, **more)
    assert read(said) is None
    assert read(said, Recent(more=NEXT)) is None                    # the answer was about several books


@pytest.mark.parametrize("said", ["show me more", "the next ones", "more", "more books", "are there any more?", "give me the next five", "what else", "show me the rest please"])
def test_the_next_ones(said):
    assert read(said, JUST_NOW) == NEXT
    assert read(said, Recent(book=BOOK)) == Ask("no_more")
    assert read(said) is None


def test_reading_on_is_for_a_page():
    on = Ask("pages", "Tide-Powered Mills", first=34, last=34, document=BOOK)
    for said in ("next page", "read the next page", "read on", "keep reading"):
        assert read(said, Recent(book=BOOK, more=on)) == on
        assert read(said, JUST_NOW) is None and read(said) is None


def test_a_title_that_was_just_named_need_not_be_called_a_book():
    assert read("what is Dune about") is None
    assert read("what is Dune about", JUST_NOW) == Ask("about", "Dune")


@pytest.mark.parametrize("said", ["what's on my calendar", "what time is it", "thank you", "remind me to read page 28", "who wrote Hamlet", "tell me more about lamps", "it is raining"])
def test_other_words_stay_what_they_are(said):
    assert read(said, JUST_NOW) is None


def test_an_ask_is_kept_as_plain_data():
    ask = Ask("within", "Dune", "spice", document=BOOK)
    assert Ask.of(ask.record()) == ask
