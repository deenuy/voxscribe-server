"""The week overview (VOX-ANS-008): the voice and the facts, with invented entries only."""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.local.tools import apple
from app.local.week import overview, ranges, speech, travel

TZ = ZoneInfo("America/Toronto")
NOW = datetime(2026, 12, 30, 11, 0, tzinfo=TZ)


def at(day: int, hour: int, minute: int = 0, month: int = 1, year: int = 2027) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=TZ)


def ev(eid: str, title: str, start: datetime, end: datetime, place: str | None = None, **kw) -> overview.Ev:
    return overview.Ev(eid, title, "Work", start, end, False, place=place, **kw)


def test_long_titles_are_cut_without_a_symbol():
    spoken = speech._short("Quarterly planning review with the whole regional team and guests")
    assert spoken == "Quarterly planning review"           # a long title ends at its first break, here "with" (render.format_title)
    assert "..." not in spoken


def test_offer_names_the_first_clash_and_things_are_counted_as_things():
    span = ranges.named(NOW, TZ)[ranges.NEXT_7]
    events = [
        ev("al", "Alpha", at(4, 10), at(4, 11)),
        ev("be", "Beta", at(4, 10, 30), at(4, 11, 30)),
        ev("wsh", "Workshop", at(1, 9), at(1, 17)),
    ]
    ov = overview.build(events, span, now=NOW, tz=TZ)
    lines = speech.week(ov, span, now=NOW, tz=TZ)
    assert lines[-1] == "Want me to go through Monday?"
    assert "Friday is your busiest." in lines
    assert not any(" events" in line for line in lines)


def test_only_two_trips_between_neighbours_are_asked():
    events = [ev(f"e{n}", f"Visit {n}", at(4, 9 + 2 * n), at(4, 10 + 2 * n), place=f"Place {n}") for n in range(4)]
    home, pairs = travel.wanted(events)
    assert len(home) == 4
    assert [(a.id, b.id) for a, b in pairs] == [("e0", "e1"), ("e1", "e2")]


def test_a_travel_clash_needs_a_trip_longer_than_the_gap():
    span = ranges.named(NOW, TZ)[ranges.NEXT_7]
    first = ev("a", "Lunch", at(4, 12), at(4, 13), place="Cafe")
    second = ev("b", "Client visit", at(4, 13, 5), at(4, 14), place="Office")
    clash = overview.build([first, second], span, now=NOW, tz=TZ, pairs={("a", "b"): {"duration_min": 20}})
    assert [c["type"] for c in clash["conflicts"]] == ["travel"]
    fine = overview.build([first, second], span, now=NOW, tz=TZ, pairs={("a", "b"): {"duration_min": 3}})
    assert fine["conflicts"] == []


def test_helper_clues_default_when_an_older_helper_sends_none():
    row = {"id": "c1", "title": "Call", "calendar": "Work", "allDay": False,
           "start": "2027-01-04T14:00:00+00:00", "end": "2027-01-04T14:30:00+00:00"}
    older = apple._event(row)
    assert older.place is None and not older.online and not older.recurring and not older.tentative
    newer = apple._event({**row, "place": "Room 4", "online": True, "recurring": True, "tentative": True})
    assert newer.place == "Room 4" and newer.online and newer.recurring and newer.tentative
