"""What an answer is made of (VOX-ANS): blocks from the records of this turn, by code. Invented people and days."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.local import answer_blocks
from app.local.ask import rules
from app.local.ask.answer import build
from app.local.ask.answer.check import checked
from app.local.ask.lists import listed
from app.local.ask.reasons import Notice

TZ = ZoneInfo("Europe/Lisbon")
NOW = datetime(2026, 5, 4, 9, 30, tzinfo=TZ)
BY_CODE = {"answered": True, "byCode": True}


def event(id_, title, start, end, **more):
    at = lambda h: (h if isinstance(h, str) else NOW.replace(hour=int(h), minute=int(h % 1 * 60)).isoformat())       # noqa: E731
    return {"id": id_, "title": title, "start": at(start), "end": at(end), "allDay": False, "calendar": "Club"} | more


def calendar(*events, words="today", days=1):
    start = NOW.replace(hour=0, minute=0)
    return listed("calendar", "apple-calendar", f"Calendar {words}", [e["title"] for e in events], ("event", "events"), some=f"You have {{count}} on your calendar {words}.", none=f"There is nothing on your calendar {words}.",
                  items=events, start=start.isoformat(), end=(start + timedelta(days=days)).isoformat(), words=words)


def reminders(*rows):
    return listed("reminders", "reminders", "Reminders to come", [r[1] for r in rows], ("reminder", "reminders"), some="You have {count} set.", none="You have no reminders set.",
                  items=[{"id": i, "title": t, "due": d} for i, t, d in rows])


DAY = (event("e1", "Hive check", 10, 11), event("e2", "Call with Mara", 10.5, 11.5), event("e3", "Honey fair", "2026-05-04", "2026-05-05", allDay=True), event("e4", "Club evening", 19, 21))


def made(question, *evidence, checks=BY_CODE, answer=None, notices=()):
    text = answer if answer is not None else build.day(evidence, question, NOW) if rules.day(question) else evidence[0]["answer"] if evidence else ""
    return build.blocks(question=question, answer=text, evidence=evidence, checks=checks, notices=notices, now=NOW)


@pytest.mark.parametrize(("said", "day"), [
    ("What's my day look like?", "today"), ("How does my day look tomorrow?", "tomorrow"), ("What does my day look like?", "today"), ("Good morning, brief me on today", "today"), ("Give me an overview of tomorrow", "tomorrow"),
    ("What is on my calendar today?", None), ("What did my day on the hive teach me?", None), ("How is my book going today?", None)])
def test_a_whole_day_is_told_from_one_list(said, day):
    assert rules.day(said) == day


def test_the_calendar_is_shown_with_what_overlaps_and_what_comes_soon():
    summary, agenda = made("What is on my calendar today?", calendar(*DAY))
    assert (summary.type, agenda.type) == ("summary", "agenda") and summary.text == "You have four events on your calendar today."
    assert [(i.title, i.conflict, i.soon) for i in agenda.items] == [("Hive check", True, True), ("Call with Mara", True, True), ("Honey fair", False, False), ("Club evening", False, False)]
    assert agenda.items[0].start.endswith("+01:00") and agenda.timeZone == "Europe/Lisbon" and agenda.items[0].source.itemId == "e1"


def test_free_time_is_what_lies_between_the_events():
    summary, slots, agenda = made("When am I free today?", calendar(*DAY))
    assert [(s.start[11:16], s.end[11:16]) for s in slots.items] == [("09:30", "10:00"), ("11:30", "18:00")] and agenda.type == "agenda"
    assert summary.text == "You are free today from 9:30 to 10:00 and 11:30 to 18:00."
    full = calendar(event("e9", "Harvest", 8, 20))
    assert made("Am I free today?", full)[0].text == "Between 9:00 and 18:00 you have no half hour free today."


def test_a_day_puts_the_most_urgent_first():
    late = reminders(("r1", "Feed the bees", NOW.replace(hour=8).isoformat()), ("r2", "Next week", (NOW + timedelta(days=7)).isoformat()))
    far = calendar(event("e4", "Club evening", 19, 21))
    summary, first, second = made("What's my day look like?", far, late)
    assert (first.type, first.items[0].title, first.items[0].overdue, len(first.items)) == ("list", "Feed the bees", True, 1) and second.type == "agenda"
    assert summary.text == 'You have one event today, next "Club evening" at 19:00. One reminder is late.'
    assert [b.type for b in made("What's my day look like?", calendar(*DAY), late)] == ["summary", "agenda", "list"]       # an event within two hours goes before what is late


def test_what_cannot_be_looked_at_is_said_with_the_way_to_change_it():
    notice = Notice("no_connector", "VoxScribe has no connector for your bank, so it could not look there.", "your bank", None)
    (only,) = made("What's my bank balance?", checks={"answered": False}, answer="", notices=[notice])
    assert only.type == "abstain" and only.missing == "your bank"


def test_an_answer_of_the_model_keeps_its_text_and_shows_the_calendar_it_cites():
    text = "Prepare the scales first [1]."
    assert [b.type for b in made("What should I prepare?", calendar(*DAY), checks={"answered": True}, answer=text)] == ["markdown", "agenda"]
    assert made("What should I prepare?", calendar(*DAY), checks={"answered": True}, answer="Nothing is needed.") == []


def test_an_entry_that_no_tool_returned_is_not_shown():
    place = calendar(*DAY)
    block = build.agenda(place, NOW)
    planted = block.model_copy(update={"items": [*block.items, block.items[0].model_copy(update={"title": "Never read", "source": block.items[0].source.model_copy(update={"itemId": "e99"})})]})
    (kept,) = checked([planted], [place])
    assert "Never read" not in [i.title for i in kept.items] and len(kept.items) == 4
    assert checked([planted.model_copy(update={"items": planted.items[-1:]})], [place]) == []


def test_every_block_can_be_stored_and_read_again():
    blocks = made("When am I free today?", calendar(*DAY))
    rows = answer_blocks.dumped(blocks)
    assert answer_blocks.dumped(answer_blocks.read(rows)) == rows
    with pytest.raises(ValueError, match="union_tag"):
        answer_blocks.read([{"type": "bank_card"}])


def test_what_to_ask_next_fits_a_button():
    assert [f.query for f in build.follow_ups("What is on my calendar today?", [calendar(*DAY)], BY_CODE)][1] == "When am I free today?"
    long = build.asked_next(["How do beekeepers in the north of the country keep their hives warm in winter?"])[0]
    assert len(long.label) <= 60 and long.label.endswith("...") and long.query.endswith("winter?")


def test_no_more_of_the_calendar_is_stored_than_the_answer_says():
    rows = answer_blocks.dumped(made("What is on my calendar today?", calendar(*[event(f"e{n}", f"Hive {n}", 9 + n / 2, 9.4 + n / 2) for n in range(12)])))
    stored = build.kept(rows, BY_CODE)
    assert len(rows[1]["items"]) == 12 and len(stored[1]["items"]) == 10 and stored[1]["more"]
    assert build.kept(rows, {"answered": True}) == []         # under a model's answer stand entries that it did not name


def test_a_day_says_how_much_is_late_and_puts_it_first():
    place = reminders(("r1", "Call Mara", NOW.replace(hour=17).isoformat()), ("r2", "Feed the bees", NOW.replace(hour=8).isoformat()), ("r3", "Order frames", "2026-05-03"))
    summary, block = made("What's my day look like?", place)
    assert summary.text == "Three reminders, two late." and [i.title for i in block.items] == ["Order frames", "Feed the bees", "Call Mara"]


@pytest.mark.parametrize(("said", "read"), [("When am I free tomorrow?", True), ("Do I have a free slot on Friday afternoon?", True), ("What times am I available next week?", True), ("Is Mara free tomorrow?", False), ("Find free courses on bees this week", False)])
def test_free_time_is_worked_out_from_the_calendar_and_by_no_model(said, read):
    found = rules.lists(said)
    assert (found is not None and found.whole and found.call.tool == "read_calendar") is read
