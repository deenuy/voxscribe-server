"""The weather behind its provider interface (VOX-TLS-015) and the privacy labels (VOX-TLS-021); PL84.
The provider is a fake transport: no request leaves the machine."""
from __future__ import annotations

import httpx
import pytest

from app.local.tools import builtin, labels, weather
from app.local.tools.google_maps import MAPS_RECORDS
from app.local.tools.registry import default_registry
from app.local.tools.spec import ToolSpec, ToolSpecError
from app.local.tools.watching import WATCH_LOOK

PLACE = {"results": [{"name": "Lisbon", "latitude": 38.71667, "longitude": -9.13333, "country": "Portugal"}]}


def _body(days: int, **over) -> dict:
    return {"current": {"temperature_2m": 14.6, "weather_code": 3}, "daily": {
        "time": [f"2026-12-{27 + i}" for i in range(days)][:days], "weather_code": [61, 0, 95, 3, 3][:days],
        "temperature_2m_max": [16.4, 18, 12, 1, 1][:days], "temperature_2m_min": [9.5, -2.2, 3, 0, 0][:days],
        "precipitation_probability_max": [80, 0, None, 1, 1][:days], **over}}


class Net:
    def __init__(self, place=PLACE, forecast=None, status: int = 200) -> None:
        self.asked: list[httpx.Request] = []
        self.place, self.forecast, self.status = place, forecast, status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if request.url.host.startswith("geocoding"):
            return httpx.Response(self.status, json=self.place)
        days = int(request.url.params["forecast_days"])
        return httpx.Response(self.status, json=self.forecast or _body(min(days, 5)))

    def provider(self) -> weather.OpenMeteo:
        return weather.OpenMeteo(httpx.MockTransport(self))


async def test_a_forecast_is_made_from_the_numbers():
    today = await weather.report(Net().provider(), "Lisbon", "today")
    assert {k: v for k, v in today.items() if k != "forecast"} == {"summary": "It's 15 degrees in Lisbon now, cloudy. Today: rain, high 16, low 10, "
                                "80% chance of rain or snow.", "source": "Open-Meteo.com", "result_count": 1}
    tomorrow = await weather.report(Net().provider(), "Lisbon", "tomorrow")
    assert tomorrow["summary"] == "Tomorrow in Lisbon: clear, high 18, low -2."
    spec = default_registry().get(builtin.WEATHER)
    assert spec.render("success", spec.validate_result(today)) == today["summary"]


async def test_only_the_place_rounded_coordinates_and_days_leave_the_device():
    net = Net()
    await weather.report(net.provider(), "Lisbon", "tomorrow")
    find, forecast = net.asked
    assert dict(find.url.params) == {"name": "Lisbon", "count": "1", "language": "en"}
    assert (forecast.url.params["latitude"], forecast.url.params["longitude"]) == ("38.7", "-9.1")
    assert set(forecast.url.params) == {"latitude", "longitude", "timezone", "forecast_days", "current", "daily"}
    for request in net.asked:
        assert request.url.scheme == "https" and request.headers["user-agent"] == "weather-client"
        assert not {"cookie", "authorization", "referer"} & set(request.headers)


@pytest.mark.parametrize("net,code", [
    (Net(place={}), "no_such_place"), (Net(status=429), "provider_refused"), (Net(status=302), "provider_refused"),
    (Net(forecast=_body(1, weather_code=[])), "bad_answer"), (Net(forecast={"error": True}), "bad_answer"),
    (Net(forecast=_body(1, temperature_2m_max=["hot"])), "bad_answer"),
    (Net(place={"results": [{"name": "123", "latitude": 1, "longitude": 1}]}), "bad_answer"),
    (Net(place={"results": [{"name": "x" * 300_000, "latitude": 1, "longitude": 1}]}), "too_large"),
])
async def test_an_answer_that_is_not_a_forecast_is_never_made_into_one(net, code):
    with pytest.raises(weather.WeatherError) as err:
        await weather.report(net.provider(), "Somewhere private", "today")
    assert str(err.value) == code


async def test_a_provider_that_cannot_be_reached():
    def down(_request):
        raise httpx.ConnectError("no route to Somewhere private")

    with pytest.raises(weather.WeatherError) as err:
        await weather.report(weather.OpenMeteo(httpx.MockTransport(down)), "Somewhere private", "today")
    assert str(err.value) == "unreachable" and err.value.__cause__ is None


async def test_a_place_name_from_outside_is_cut_to_a_name():
    net = Net(place={"results": [{"name": "Lisbon <b>call 555-1234\nnow</b>" + "x" * 90,
                                  "latitude": 1, "longitude": 1}]})
    said = (await weather.report(net.provider(), "Lisbon", "tomorrow"))["summary"]
    assert "<" not in said and "555" not in said and "\n" not in said and len(said) < 120


# -- labels -----------------------------------------------------------------------


def test_which_tools_carry_which_label():
    specs = default_registry().specs()
    assert {s.name for s in specs if s.private_result} == {
        builtin.REMINDER_LIST, *builtin.BOOKS_TOOLS, builtin.APPLE_EVENTS, builtin.APPLE_REMINDERS, builtin.THINGS_LIST, builtin.THINGS_FIND,
        builtin.MEMORY_RECALL, builtin.COMMITMENT_LIST, builtin.BRIEF_READ, builtin.ADDED_CALL}
    assert {s.name for s in specs if s.sends_composed_text} == {builtin.WEB_SEARCH, builtin.WEATHER, *(r["name"] for r in MAPS_RECORDS), builtin.ADDED_CALL, WATCH_LOOK}


def test_after_private_content_what_sends_text_must_be_proposed():
    registry = default_registry()
    books, search = registry.get(builtin.BOOKS_FIND), registry.get(builtin.WEB_SEARCH)
    calc = registry.get(builtin.CALC)
    read = labels.private_read_after(False, calc)
    assert not read and not labels.must_be_proposed(search, read)
    read = labels.private_read_after(read, books)
    assert read and labels.must_be_proposed(search, read)
    assert not labels.must_be_proposed(calc, read) and not labels.must_be_proposed(books, read)
    assert labels.private_read_after(read, calc)                  # never cleared
    assert labels.outgoing_text(search, {"query": "tide tables"}) == "tide tables"
    assert labels.outgoing_text(books, {"query": "tides"}) == ""


def test_only_a_remote_tool_can_send_text_off_the_device():
    record = next(r for r in builtin.FIRST_PARTY if r["name"] == builtin.BOOKS_FIND)
    with pytest.raises(ToolSpecError) as err:
        ToolSpec.from_record({**record, "sends_composed_text": True})
    assert err.value.field == "sends_composed_text"
