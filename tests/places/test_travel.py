"""The way somewhere (VOX-TLS-031): how a question is read, what is made of Google's answer, and what is said of it. The town, the places and
Google's answers are invented; there is no network, no database and no model."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.local import assembled
from app.local.places import kept, maps, saved, travel, where
from app.local.tools import google_maps
from app.local.tools.runtime import ToolFailed

NOW = datetime(2031, 5, 6, 10, 52, tzinfo=timezone(timedelta(hours=-5)))
HOME = saved.SavedPlace("1", "home", "Home", "12 Secret Lane, Barrowford", "home_place")
PLACES = {      # id -> name, latitude, longitude, town
    "home_place": ("12 Secret Lane", 10.0, 20.0, "Barrowford"), "lumen_far": ("Lumen Cinema", 10.2, 20.0, "Norwick"), "lumen_near": ("Lumen Cinema", 10.09, 20.0, "Norwick"),
    "lumen_parking": ("Lumen Cinema Parking", 10.05, 20.0, "Norwick"), "lumen_other": ("Lumen Cinema", 10.01, 20.0, "Tilbrook"), "garnet_hall": ("Garnet Hall", 10.02, 20.01, "Barrowford"),
    "small_airport": ("Barrowford Airfield Airport", 10.01, 20.0, "Barrowford"), "airline_desk": ("Skylark Air - Barrowford International Airport", 10.099, 20.1, "Tilbrook"), "far_airport": ("Norwick International Airport", 11.7, 20.0, "Norwick"),
    "airport_shuttle": ("Barrowford International Airport Shuttle", 10.005, 20.0, "Barrowford"), "large_airport": ("Barrowford International Airport", 10.1, 20.1, "Tilbrook")}
KNOWS = {"lu ?men.*norw": ("lumen_far", "lumen_other", "lumen_parking", "lumen_near"), "garnet": ("garnet_hall",), "airport": ("small_airport", "airline_desk", "large_airport")}


class World:
    def __init__(self, monkeypatch, *, places=(HOME,), routes: bool = True, fails: str = "", slower: float = 1.4) -> None:
        self.app, self.calls = SimpleNamespace(state=SimpleNamespace()), []
        self.routes, self.fails, self.slower = routes, fails, slower

        async def state(_app):
            return None

        async def everything(_self):
            return list(places)

        async def call(_app, _name, args, _ctx, look, **_more):
            try:
                await look(args)
            except ToolFailed as exc:
                return SimpleNamespace(executed=False, status="failed", error_code=exc.code)
            return SimpleNamespace(executed=True, status="ok", error_code=None)
        for module in (travel, where):
            monkeypatch.setattr(module, "on", lambda _app: True)
        for module in (travel, maps):
            monkeypatch.setattr(module, "tool_runtime", SimpleNamespace(call=call))
        monkeypatch.setattr(assembled, "now_of", lambda _app: NOW)
        monkeypatch.setattr(google_maps, "state", state)
        monkeypatch.setattr(google_maps, "ask", self.ask)
        monkeypatch.setattr(saved.SavedPlaces, "all", everything)
        monkeypatch.setattr(saved.SavedPlaces, "for_app", classmethod(lambda cls, _app: cls(None)))
        monkeypatch.setattr(saved, "_POINTS", {("t", "x"): (0.0, 0.0)})

    async def ask(self, _app, args, tool="search_places"):
        self.calls.append((tool, args))
        if self.fails:
            raise google_maps.MapsFailed(self.fails)
        if tool == "search_places":
            asked = args["text_query"].casefold()
            ids = ("home_place",) if "secret" in asked else next((v for k, v in KNOWS.items() if re.search(k, asked)), ())
            return {"places": [{"id": i, "location": {"latitude": PLACES[i][1], "longitude": PLACES[i][2]}, "attribution": {"title": f"{PLACES[i][0]} - Google Maps"}} for i in ids],
                    "summary": " ".join(f"**{PLACES[i][0]}** (4.1 · 3 Mill Road, {PLACES[i][3]}, ON A1B 2C3) is there [{n}]." for n, i in enumerate(ids))}
        if not self.routes:
            return {}
        a, b = PLACES[args["origin"]["placeId"]], PLACES[args["destination"]["placeId"]]
        km = travel.straight_km(a[1], a[2], b[1], b[2]) * 1.2
        seconds = km / {"DRIVE": 40, "WALK": 5, "BICYCLE": 15, "TRANSIT": 25}[args["travelMode"]] * 3600
        if args["travelMode"] == "DRIVE" and args.get("routingPreference"):
            seconds *= self.slower
        return {"routes": [{"duration": f"{seconds:.0f}s", "distanceMeters": int(km * 1000)}]}

    async def says(self, text: str, session: str | None = None) -> str | None:
        answer = await where.told(self.app, text, session)
        return where.spoken(answer) if answer is not None else None



async def test_the_contract_has_every_field_and_nothing_private(monkeypatch):
    world = World(monkeypatch)
    got = await travel.travel_estimate(world.app, "Lumen in Norwick")
    assert list(got) == ["status", "origin", "destination", "alternatives", "mode", "distance_km", "distance_type", "duration_min", "duration_typical_min", "traffic",
                         "depart_at", "arrive_at", "source", "attribution", "computed_at"]
    assert (got["status"], got["origin"], got["distance_type"], got["traffic"]) == ("ok", {"label": "home", "type": "home"}, "route", "heavier")
    assert got["duration_min"] > got["duration_typical_min"] and got["attribution"] == "Google Maps"
    assert not re.search(r"secret|home_place|latitude|10\.0", str(got), re.I)


async def test_of_several_the_nearest_in_the_named_town_and_another_is_mentioned(monkeypatch):
    world = World(monkeypatch)
    got = (await travel.find(world.app, "lu men in norwic")).estimate          # misheard, and in two words
    assert (got.destination.place_id, got.destination.area, [a.place_id for a in got.alternatives]) == ("lumen_near", "Norwick", ["lumen_far"])
    said = await world.says("How far to reach Lumen in Norwick?")
    assert said == ("It's about 25 minutes by car with traffic to Lumen Cinema in Norwick from home, around 12 kilometres. That's the closest one, and there's another about 27 kilometres away.")


async def test_the_next_questions_go_on_from_the_last(monkeypatch):
    world = World(monkeypatch)
    await world.says("How far is Lumen in Norwick?", "s")
    assert "on foot to Lumen Cinema" in await world.says("What about walking?", "s")
    assert "around 27 kilometres" in await world.says("And the other one?", "s")
    answer = await where.told(world.app, "how long by bus", "s")          # how far the other one is by car is no distance by bus
    assert "by public transit" in answer.text and "another" not in answer.text and [i.km is None for i in answer.block.items] == [False, True]
    assert (await world.says("From Garnet Hall to Lumen in Norwick", "s")).endswith("from Garnet Hall, around 9 kilometres. That's the closest one, and there's another about 24 kilometres away.")
    assert await world.says("What about walking?", "another conversation") is None


async def test_a_vague_question_after_something_else_is_no_way(monkeypatch):
    world = World(monkeypatch)
    await world.says("How far is Garnet Hall?", "s")
    assert await world.says("Am I free at 2?", "s") is None
    assert await world.says("what about at 3?", "s") is None and await world.says("and the other one?", "s") is None
    assert "on foot" in await world.says("how long to walk there?", "s")


async def test_a_new_spoken_session_goes_on_from_the_last_spoken_way(monkeypatch):
    world = World(monkeypatch)
    assert await world.says("what about by bike?", "typed") == where.WHERE_TO          # never left to a model, which makes a time up
    await where.told(world.app, "How far is Garnet Hall?", "first", aloud=True)
    answer = await where.told(world.app, "what about by bike?", "second", aloud=True)
    assert "by bike to Garnet Hall" in answer.text
    assert await where.told(world.app, "and the other one?", "third", aloud=True) is None
    assert await world.says("What about walking?", "another chat") is None


async def test_a_place_may_be_the_whole_answer_when_vox_asked_for_one(monkeypatch):
    world = World(monkeypatch)
    assert await world.says("How long by transit?", "s") == where.WHERE_TO
    assert "by public transit to Garnet Hall" in await world.says("Garnet Hall", "s")
    await world.says("How far is Zorblax Palace?", "t")
    assert await world.says("Never mind", "t") is None


async def test_a_time_to_be_there_gives_a_time_to_leave(monkeypatch):
    world = World(monkeypatch)
    await world.says("How far is Garnet Hall?", "s")
    assert await world.says("When should I leave to get there by 7?", "s") == "Leave around 6:50 to get there by 7. It's about 6 minutes by car to Garnet Hall in Barrowford from home."
    assert [a.get("departureTime", "")[:16] for t, a in world.calls if t == "compute_routes"][-1] == "2031-05-06T18:55"
    assert await world.says("when should I leave?", "t") is None
    assert await world.says("When should I leave to get there by 7?", "t") == where.WHERE_TO


async def test_no_time_is_made_up(monkeypatch):
    said = await World(monkeypatch, routes=False).says("How far is Garnet Hall?")
    assert said == "It's about 3 kilometres in a straight line to Garnet Hall in Barrowford from home. I couldn't get a travel time right now."
    over = World(monkeypatch, fails="allowance_used")
    assert (await travel.travel_estimate(over.app, "Garnet Hall"))["status"] == "unavailable"
    assert "minute" not in await over.says("How far is Garnet Hall?")
    nowhere = World(monkeypatch)
    assert await nowhere.says("How far is Zorblax Palace in Norwick?") == "I couldn't find Zorblax Palace in Norwick. Did you mean somewhere else?"
    homeless = World(monkeypatch, places=())
    assert await homeless.says("How far is Garnet Hall?") == where.NO_HOME and homeless.calls == []


async def test_the_airport_is_the_international_one(monkeypatch):
    world = World(monkeypatch)
    assert (await travel.find(world.app, "the airport")).estimate.destination.place_id == "large_airport"


@pytest.mark.parametrize(("known", "place", "name"), [
    (("far_airport", "airline_desk", "small_airport"), "airline_desk", "Barrowford International Airport"),         # the far one has the cleaner name
    (("far_airport", "airport_shuttle", "airline_desk", "large_airport"), "large_airport", "Barrowford International Airport"),
    (("far_airport", "small_airport"), "small_airport", "Barrowford Airfield Airport"),
    (("far_airport",), "far_airport", "Norwick International Airport")])
async def test_the_airport_is_never_a_far_one_when_there_is_one_near(monkeypatch, known, place, name):
    monkeypatch.setitem(KNOWS, "airport", known)
    to = (await travel.find(World(monkeypatch).app, "the airport")).estimate.destination
    assert (to.place_id, to.name) == (place, name)


async def test_what_is_said_is_in_the_answer_and_is_not_written_down(monkeypatch):
    world = World(monkeypatch)
    for text in ("How far is Lumen in Norwick?", "How long to walk to Garnet Hall?", "How long to drive to the airport at 5 pm?", "How far is home from Garnet Hall?"):
        answer = await where.told(world.app, text)
        line = where.spoken(answer)
        assert len(re.findall(r"[.?!](?=\s|$)", line)) <= 2 and not re.search(r"\bkm\b|\bmin\b|http|[*#&/]", line)
        assert kept.unsaid(line).strip() == where.KEPT and kept.unsaid(line[:-9]).strip().startswith(where.KEPT)
        everything = answer.text + answer.block.model_dump_json() + answer.kept + answer.kept_block.model_dump_json()
        assert not re.search(r"secret|home_place", everything, re.I)
        assert "Lumen Cinema" not in answer.kept_block.model_dump_json()


@pytest.mark.parametrize("text", ["How far along is my project?", "how far is the moon", "How long to boil an egg?", "how long does it take to learn French", "How long to the weekend?", "from Monday to Friday",
                                  "How far are we in the project?", "how long is the movie", "How long until dinner?", "When should I leave for my meeting?", "Find a cafe nearby", "how far is it"])
async def test_other_questions_are_left_alone(monkeypatch, text):
    world = World(monkeypatch)
    await world.says("How far is Garnet Hall?", "s")
    world.calls.clear()
    assert await world.says(text) is None and world.calls == []
    if text != "how far is it":
        assert await world.says(text, "s") is None


@pytest.mark.parametrize(("text", "hour", "minute"), [("by 7", 19, 0), ("by 7 am", 7, 0), ("at half past six tonight", 18, 30), ("by quarter to eight", 19, 45), ("for a 7:15 PM show", 19, 15), ("by noon", 12, 0), ("by 11", 11, 0)])
def test_a_time_is_the_next_one(text, hour, minute):
    trip = where.asks(f"When should I leave to get there {text}?", [], NOW)
    assert (trip.arrive.hour, trip.arrive.minute) == (hour, minute) and trip.arrive > NOW


def test_minutes_and_kilometres_as_they_are_said():
    assert [where.said_minutes(n) for n in (1, 59, 60, 70, 121)] == ["1 minute", "59 minutes", "an hour", "an hour and 10 minutes", "2 hours and 1 minute"]
    assert [where.said_kilometres(km) for km in (0.4, 1.0, 1.96, 2.5, 9.6)] == ["0.4 kilometres", "1 kilometre", "2 kilometres", "3 kilometres", "10 kilometres"]
    assert where.said_name("Moss & Sons (Main) | Shop A1B 2C3") == "Moss and Sons"
