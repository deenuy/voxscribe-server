"""Questions that have one right answer, from real ones that were answered wrongly: a part told as the whole, a word that
was dropped, a question taken for evidence. The library is the invented one of evals/ask, which always finds something."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.local.ask import library as shelf
from app.local.ask import nodes
from app.local.voice.reminder_store import ReminderStore
from evals.ask import library as invented
from tests.ask.conftest import Script, asked, do, document, recording
from tests.ask.test_connected_lists import event, helper, tomorrow  # noqa: F401 - a fixture
from tests.devices_fakes import FakeMac, todo


@pytest.fixture
def books(running, library):
    service = library()
    service._look_up = invented.look_up
    return service


async def by_code(app, question: str) -> dict:
    """The answer to a question that no model may be asked about."""
    models = Script(None)
    result, _ = await asked(app, question, models)
    assert models.sees == [] and result["checks"]["byCode"] and result["checks"]["claims"] == result["checks"]["supported"] > 0, result
    return result


def lines(result) -> list[str]:
    return [x for x in result["answer"].splitlines() if x.startswith("- ")]


# 1. chapters, authors, what a book is about, pages

async def test_the_chapters_are_the_librarys_list_and_all_of_them(running, books):
    result = await by_code(running[0], "What are the chapters of Keeping the Orran Light?")
    assert result["answer"].splitlines()[0] == "Your library lists 13 chapters for Keeping the Orran Light [1]."
    assert len(lines(result)) == 13 and lines(result)[3] == "- The fog bell, page 36 [1]"
    assert "bookhound_search_passages" not in books.calls() and await shelf.used(running[0].state.store.pool) < 100


async def test_a_long_list_says_how_much_of_it_is_shown(running, books, monkeypatch):
    monkeypatch.setitem(invented.CHAPTERS, "Keeping the Orran Light", [f"Chapter number {n}" for n in range(1, 41)])
    app, http = running
    result = await by_code(app, "What are the chapters of Keeping the Orran Light?")
    assert len(lines(result)) == 26 and lines(result)[-1] == "- and 15 more [1]" and result["checks"]["rest"] == {"label": "Show all 40", "open": False}
    whole = (await http.get(f"/v1/ask/runs/{result['id']}/sources/1")).json()["text"]
    assert whole.count("\n- ") == 40


@pytest.mark.parametrize("question, answer", [
    ("Who wrote Tides and Moorings?", "Tides and Moorings is by Bo Mist and Ada Harbour [1]."),
    ("Who is the author of The Herring Years?", "The Herring Years is by Bo Mist [1]."),
    ("How many pages does The Herring Years have?", "The Herring Years has 4 pages [1]."),
    ("Do I have the book Tides and Moorings?", "Yes, you have Tides and Moorings, by Bo Mist and Ada Harbour, from 2008, with 4 pages [1]."),
    ("What are the chapters of Building the Clinker Boat?", "Your library has Building the Clinker Boat, but no list of its chapters [1].")])
async def test_one_fact_of_a_book(running, books, question, answer):
    assert (await by_code(running[0], question))["answer"] == answer


async def test_what_a_book_is_about_is_the_librarys_own_summary(running, books):
    result = await by_code(running[0], "What is The Herring Years about?")
    assert result["answer"] == "This is the library's summary of The Herring Years. The rise and the end of the herring trade in one small town. [1]"


async def test_a_page_is_opened_and_its_text_is_not_kept(running, books):
    app, http = running
    result = await by_code(app, "Read page 2 of Tides and Moorings")
    assert result["answer"] == "This is page 2 of Tides and Moorings [1]." and result["checks"]["rest"] == {"label": "Show the page", "open": True}
    assert "bow line" in (await http.get(f"/v1/ask/runs/{result['id']}/sources/1")).json()["text"] and books.calls().count("bookhound_read_pages") == 1
    two = await by_code(app, "Read pages 2 to 3 of Tides and Moorings")
    assert two["answer"] == "This is pages 2 to 3 of Tides and Moorings [1]."
    none = await by_code(app, "Read page 9 of Tides and Moorings")
    assert none["answer"] == "Tides and Moorings has 4 pages, so there is no page 9 [1]."


async def test_two_things_asked_of_one_book(running, books):
    result = await by_code(running[0], "What are the chapters of Tides and Moorings and who wrote it?")
    assert len(lines(result)) == 4 and "Tides and Moorings is by Bo Mist and Ada Harbour [1]." in result["answer"]


# 2. by an author

async def test_the_books_of_an_author_are_a_list(running, books):
    result = await by_code(running[0], "Books by Bo Mist")
    assert result["answer"].splitlines()[0] == "You have 2 books by Bo Mist [1]."
    assert sorted(lines(result)) == ["- The Herring Years, 2015 [1]", "- Tides and Moorings, with Ada Harbour, 2008 [1]"]
    none = await by_code(running[0], "Books by Doug Nobody")
    assert none["answer"] == "I found no book in your library that names Doug Nobody as an author [1]."


async def test_a_search_by_author_that_did_not_reach_the_end_says_so(running, books, monkeypatch):
    real = invented.look_up

    def never_ends(name, args):
        found = real(name, args | {"offset": 0} if name == "bookhound_find_documents" else args)
        return found | {"next_offset": args.get("offset", 0) + 10} if name == "bookhound_find_documents" else found
    books._look_up = never_ends
    result = await by_code(running[0], "Books by Bo Mist")
    assert "at least 2 books" in result["answer"] and "cannot search by author alone, so there may be more" in result["answer"]


# 3. inside one book

async def test_what_one_book_says_is_looked_for_in_that_book(running, books):
    models = Script(None, writes=["It was rung by hand [1]."])
    result, _ = await asked(running[0], "What does Keeping the Orran Light say about the bell?", models)
    assert {s["title"] for s in result["sources"]} == {"Keeping the Orran Light"} and [p for p, _, _ in models.sees][:2] == ["write", "verify"]
    assert books.calls()[0] == "bookhound_find_documents" and "plan" not in [p for p, _, _ in models.sees]


async def test_a_book_that_says_nothing_of_it_is_told_and_others_are_named_as_others(running, books):
    models = Script(None, writes=["Building the Clinker Boat says that larch keeps out rot [1]."])
    result, _ = await asked(running[0], "What does The Herring Years say about larch?", models)
    assert result["notices"][0]["text"] == "I found nothing about larch in The Herring Years. This is what other books say."
    assert {s["title"] for s in result["sources"]} == {"Building the Clinker Boat"} and "other books" in models.saw("write")[0] and "Question: What do these books say about larch?" in models.saw("write")[0]
    nothing = await by_code(running[0], "What does The Herring Years say about zorbleflux?")
    assert nothing["answer"] == "I found nothing about zorbleflux in The Herring Years, and nothing in your other books [1]."


@pytest.mark.parametrize("said, answer, gaps", [
    ("The bell was rung by hand [1]. The provided passages do not contain information about its price.", "The bell was rung by hand [1].", ["its price"]),
    ("According to the provided passages, the bell was rung by hand [1].", "The bell was rung by hand [1].", []),
    ("The passages do not mention a price.", nodes.NOT_FOUND, [])])
async def test_the_writer_never_speaks_of_its_passages(running, books, said, answer, gaps):
    result, _ = await asked(running[0], "Why was the bell of the Orran Light rung by hand?", Script(None, writes=[said]))
    assert (result["answer"], result["gaps"]) == (answer, gaps)


async def test_a_citation_in_front_of_its_sentence_is_read_with_it(running, books):
    said = "[1] A bell was hung on the seaward side. [1] It was rung by hand.\n\n[2] Mira Tolland was the last."
    result, _ = await asked(running[0], "Why was the bell of the Orran Light rung by hand?", Script(None, writes=[said]))
    assert result["answer"] == "A bell was hung on the seaward side [1]. It was rung by hand [1].\n\nMira Tolland was the last [2]." and result["checks"]["supported"] == 3


# 4. a word that nobody knows

@pytest.mark.parametrize("question", ["Do I have a book on zorbleflux?", "Are there any books about zorbleflux in my library?"])
async def test_no_book_on_a_word_that_no_book_has(running, books, question):
    app, _ = running
    await document(app, "Book fair", "Do you have a book to sell? Bring a book to the fair.")
    result = await by_code(app, question)
    assert result["answer"] == "You have no book on zorbleflux in your library [1]."


async def test_the_books_on_a_subject_are_a_list(running, books):
    result = await by_code(running[0], "Do I have a book on tides?")
    assert result["answer"].splitlines() == ["Yes, you have 1 book on tides [1].", "", "- Tides and Moorings, by Bo Mist and Ada Harbour, 2008 [1]"]


async def test_the_word_that_was_asked_about_has_to_be_there(running):
    app, _ = running
    await document(app, "Book fair", "What do the notes say about a book? They say that a book is sold.")
    result, _ = await asked(app, "What do the notes say about zorbleflux?", Script(None))
    assert result["sources"] == [] and result["answer"] == nodes.NOTHING


async def test_a_part_that_points_back_is_found_by_its_own_words(running):
    app, _ = running
    await recording(app, "Harbour board", "The pier repair will cost forty thousand crowns.", "The work starts on the second of March.", "Lunch was good.")
    await document(app, "Launch notes", "If the launch does not start, look at the fuel tap.", "The cost of a pier is high.")
    result, _ = await asked(app, "What will the pier repair cost, and when does it start?", Script(None, writes=["It costs forty thousand crowns [1] and starts in March [2]."]))
    assert {s["ref"].get("startMs") for s in result["sources"]} >= {0, 100_000}


# 5. a question is not evidence

async def test_what_the_person_only_asked_is_no_evidence(running):
    app, _ = running
    talk = await recording(app, "Conversation", origin="wake")
    for n, said in enumerate(("what is the depth of the harbour", "Tell me about the harbour depth", "can you look up how deep my harbour is", "The depth of my harbour is nine metres")):
        await do(app, "INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at) VALUES (gen_random_uuid(), %s, %s, %s, now())", talk, n, said)
    models = Script(None, writes=["It is nine metres deep [1]."])
    result, _ = await asked(app, "How deep did I say my harbour is, what depth?", models)
    assert [s["kind"] for s in result["sources"]] == ["conversation"] and "nine metres" in models.saw("write")[0] and "Tell me" not in models.saw("write")[0]
    world, _ = await asked(app, "What is the usual depth of a harbour?", Script(None, writes=["x"]))
    assert world["sources"] == []


# 6. lists that a person reads

async def test_a_list_leaves_out_what_the_question_says_and_ends_after_ten(running):
    app, http = running
    today = datetime.now(UTC).date().isoformat()
    async with FakeMac(http) as mac:
        mac.lists = {"today": [todo("Pay the pier fee - $406", when=today, project="Boat"), todo("", when=today), *(todo(f"Errand {n}", when=today) for n in range(23))]}
        result = await by_code(app, "What is in Things today?")
        rows = lines(result)
        assert len(rows) == 11 and rows[-1] == "- and 15 more [1]" and rows[0] == "- Pay the pier fee - $406; in Boat [1]" and rows[1] == "- a to-do without a title [1]"
        assert result["checks"]["rest"] == {"label": "Show all 25", "open": False} and "\\" not in result["answer"] and "for " not in "".join(rows[:-1])
        assert (await http.get(f"/v1/ask/runs/{result['id']}/sources/1")).json()["text"].count("\n- ") == 25


async def test_one_day_of_the_calendar_is_told_without_its_date_on_each_line(running, helper):  # noqa: F811
    helper.events = [event("Dentist", tomorrow(9)), event("Fair", tomorrow(12), 2)]
    result = await by_code(running[0], "What do I have tomorrow?")
    assert "- 09:00 to 10:00: Dentist (Home) [1]" in result["answer"] and "2026" not in result["answer"]


# 7. sentences that a person would say

async def test_empty_lists_are_told_as_a_person_would(running, helper):  # noqa: F811
    app, http = running
    helper.access["reminders"] = "denied"
    assert (await by_code(app, "What reminders do I have?"))["answer"] == "You have no reminders set [1]."
    assert (await by_code(app, "What did I promise?"))["answer"] == "You have no open promises [1]."
    assert (await by_code(app, "What am I waiting for?"))["answer"] == "You are waiting for nothing that is written down [1]."
    async with FakeMac(http):
        assert (await by_code(app, "What is in Things today?"))["answer"] == "You have no to-dos in Things for today [1]."


async def test_both_kinds_of_reminders_are_named_when_the_question_names_none(running, helper):  # noqa: F811
    app, _ = running
    assert (await by_code(app, "What reminders do I have?"))["answer"] == "You have no reminders set, here or in Apple Reminders [1]."
    helper.reminders = [{"id": "1", "title": "Buy rope", "list": "Pier", "due": None}]
    assert (await by_code(app, "What reminders do I have?"))["answer"].splitlines() == ["You have no reminders set here, and one in Apple Reminders [1].", "", "- Buy rope (Pier) [1]"]
    await ReminderStore.for_pool(app.state.store.pool).add(kind="reminder", text="Wind the clock", fire_at=tomorrow(9), time_zone="UTC", created_at=datetime.now(UTC))
    both = (await by_code(app, "What reminders do I have?"))["answer"]
    assert both.splitlines()[0] == "You have one reminder set here, and one in Apple Reminders [1]." and "Wind the clock" in both and "Buy rope" in both


async def test_a_title_without_the_word_book_falls_back_when_the_library_has_none(running, books):
    app, _ = running
    await document(app, "Letters", "The Silver Pier Song was written by Tom of the north quay.")
    models = Script(None, writes=["Tom of the north quay wrote it [1]."])
    result, _ = await asked(app, "Who wrote The Silver Pier Song?", models)
    assert result["checks"]["answered"] and result["sources"][0]["kind"] == "document"


async def test_a_library_that_is_not_there_is_told_whatever_is_asked_of_it(running):
    for question in ("What are the chapters of Tides and Moorings?", "Books by Bo Mist", "What do my books say about fog?"):
        models = Script(None)
        result, _ = await asked(running[0], question, models)
        assert [n["text"] for n in result["notices"]] == ["The Book library connector is not configured. You can set it up in Tools."] and result["answer"] == "" and models.sees == []


# 8. the same kinds of fault, looked for

@pytest.mark.parametrize("question, answer", [
    ("How many books do I have?", "The library cannot list or count all of its books. Ask for a subject, a title or an author. [1]"),
    ("Do I have The Herring Years?", "Yes, you have The Herring Years, by Bo Mist, from 2015, with 4 pages [1]."),
    ("What is chapter 4 of Keeping the Orran Light about?", "The library's list for Keeping the Orran Light has no chapter numbers. Its entry 4 is The fog bell, page 36. [1]"),
    ("What is the last chapter of Keeping the Orran Light?", "The last chapter in the library's list for Keeping the Orran Light is The automatic light, page 135 [1]."),
    ("What is chapter 40 of Keeping the Orran Light?", "The library lists no chapter 40 for Keeping the Orran Light [1]."),
    ("Does The Herring Years have a chapter on drifters?", "Yes, this chapter of The Herring Years has it in its title [1].\n\n- The drifters, page 36 [1]"),
    ("Does The Herring Years have a chapter on larch?", "No chapter title of The Herring Years names larch. A chapter may still speak of it. [1]"),
    ("Which is the newest book by Bo Mist?", "The newest book by Bo Mist in your library is The Herring Years, 2015 [1]."),
    ("When was The Herring Years published?", "The Herring Years is from 2015 [1]."),
    ("What does The Silver Pier say about rope?", "You have no book called The Silver Pier in your library [1].")])
async def test_more_questions_with_one_right_answer(running, books, question, answer):
    assert (await by_code(running[0], question))["answer"] == answer


async def test_a_book_that_only_mentions_it_is_not_denied(running, books):
    result = await by_code(running[0], "Which of my books mention mercury?")
    assert result["answer"].splitlines()[0] == "You have no book on mercury in your library, but these pages speak of it [1]." and lines(result) == ["- Keeping the Orran Light, page 4 [1]"]
    wrote = await by_code(running[0], "What did Ada Harbour write?")
    assert wrote["answer"].startswith("You have 2 books by Ada Harbour [1].")
