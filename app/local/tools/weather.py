"""The weather behind `weather.forecast` (VOX-TLS-015): one small provider interface, one provider,
and the sentence made from its numbers.

It runs inside its own tool server (app/local/connectors/servers/weather_server.py), which is started
only when the operator has named a provider (VOXSCRIBE_WEATHER_PROVIDER) and the network decision
allows it. What leaves the device: the place the person named, that place's coordinates rounded to
one decimal degree (about eleven kilometres), and how many days are wanted. No account, no key and
nothing else about the person or the device.

Open-Meteo: no key, worldwide with place names, free for non-commercial use within its call limits;
its data is CC BY 4.0, so `source` has to be shown beside a forecast (https://open-meteo.com/en/terms).
A product with subscriptions or advertisements needs its paid plan or another provider.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

import httpx

from app.local.counting import form

TIMEOUT_S = 4.0
MAX_BODY = 256 * 1024
PERIODS = {"today": 1, "tomorrow": 2, "week": 7}      # days to ask for


class WeatherError(Exception):
    """No forecast. Carries a code, never the place."""


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class Day:
    on: date
    sky: str
    high: int
    low: int
    rain_chance: int | None


@dataclass(frozen=True)
class Forecast:
    now: int                 # degrees Celsius
    sky: str
    days: tuple[Day, ...]    # today first


class WeatherProvider(Protocol):
    source: str              # shown beside every forecast

    async def find(self, place: str) -> Place | None: ...

    async def forecast(self, latitude: float, longitude: float, days: int) -> Forecast: ...


# The WMO weather codes Open-Meteo reports, in words.
_SKY = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "foggy", 48: "foggy"}
_SKY |= dict.fromkeys((51, 53, 55), "drizzle") | dict.fromkeys((56, 57, 66, 67), "freezing rain")
_SKY |= dict.fromkeys((61, 63, 65), "rain") | dict.fromkeys((80, 81, 82), "showers")
_SKY |= dict.fromkeys((71, 73, 75, 77), "snow") | dict.fromkeys((85, 86), "snow showers")
_SKY |= dict.fromkeys((95, 96, 99), "thunderstorms")


class OpenMeteo:
    source = "Open-Meteo.com"
    PLACES = "https://geocoding-api.open-meteo.com/v1/search"
    FORECAST = "https://api.open-meteo.com/v1/forecast"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def find(self, place: str) -> Place | None:
        """The best known place of that name. With a region after a comma ("London, Ontario"), only one that
        lies there: a forecast for the other London would be believed."""
        name, _, region = (part.strip() for part in place.partition(","))
        body = await self._get(self.PLACES, {"name": name, "count": 20 if region else 1, "language": "en"})
        found = body.get("results")
        if not isinstance(found, list):
            return None
        if region:
            found = [p for p in found if region.casefold() in {
                str(p.get(key) or "").casefold() for key in ("admin1", "admin2", "country", "country_code")}]
        if not found:
            return None
        first = found[0]
        said = f"{_name(first['name'])}, {_name(region)}" if region else _name(first["name"])
        return Place(said, _number(first["latitude"]), _number(first["longitude"]))

    async def forecast(self, latitude: float, longitude: float, days: int) -> Forecast:
        body = await self._get(self.FORECAST, {
            "latitude": latitude, "longitude": longitude, "timezone": "auto", "forecast_days": days,
            "current": "temperature_2m,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                     "precipitation_probability_max"})
        now, daily = body["current"], body["daily"]
        columns = zip(daily["time"], daily["weather_code"], daily["temperature_2m_max"],
                      daily["temperature_2m_min"], daily["precipitation_probability_max"],
                      strict=True)
        return Forecast(
            now=round(_number(now["temperature_2m"])), sky=_sky(now["weather_code"]),
            days=tuple(Day(date.fromisoformat(on), _sky(code), round(_number(high)),
                           round(_number(low)),
                           None if rain is None else round(_number(rain)))
                       for on, code, high, low, rain in columns))

    async def _get(self, url: str, params: dict) -> Mapping[str, Any]:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=self._transport, trust_env=False,
                                     headers={"User-Agent": "weather-client"}) as client:
            async with client.stream("GET", url, params=params) as response:
                if response.status_code != 200:
                    raise WeatherError("provider_refused")
                body = bytearray()
                async for part in response.aiter_bytes():
                    body += part
                    if len(body) > MAX_BODY:
                        raise WeatherError("too_large")
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            raise WeatherError("bad_answer")
        return parsed


PROVIDERS: dict[str, type] = {"open-meteo": OpenMeteo}


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise WeatherError("bad_answer")
    return float(value)


def _sky(code: Any) -> str:
    return _SKY.get(int(_number(code)), "mixed weather")


def _name(text: Any) -> str:
    """A place name from outside: letters, spaces and a few marks, short enough to say."""
    name = " ".join(re.sub(r"[^\w .'\-]|[\d_]", " ", str(text)).split())[:60]
    if not name:
        raise WeatherError("bad_answer")
    return name


def _day_line(label: str, day: Day) -> str:
    rain = f", {day.rain_chance}% chance of rain or snow" if day.rain_chance else ""
    return f"{label}: {day.sky}, high {day.high}, low {day.low}{rain}."


def _summary(place: Place, found: Forecast, period: str) -> str:
    """The answer, made only from the place's name and the provider's numbers. Celsius."""
    if period == "tomorrow":
        return _day_line(f"Tomorrow in {place.name}", found.days[1])
    degrees = form(abs(found.now), "degree")
    lead = f"It's {found.now} {degrees} in {place.name} now, {found.sky}."
    if period == "today":
        return f"{lead} {_day_line('Today', found.days[0])}"
    return " ".join([lead, *(_day_line(d.on.strftime("%A"), d) for d in found.days)])


def _as_json(place: Place, found: Forecast, period: str) -> str:
    """The same numbers for a screen, as JSON (app/local/tool_graphs/weather.py makes a card of it)."""
    days = found.days[1:2] if period == "tomorrow" else found.days
    shown = {"place": place.name, "days": [{"day": d.on.isoformat(), "sky": d.sky, "high": d.high, "low": d.low, "wet": d.rain_chance} for d in days]}
    return json.dumps(shown | ({} if period == "tomorrow" else {"now": found.now, "sky": found.sky}), ensure_ascii=False)


async def report(provider: WeatherProvider, place: str, period: str) -> dict[str, Any]:
    """The `weather.forecast` result. WeatherError when there is no forecast to give."""
    try:
        where = await provider.find(place)
        if where is None:
            raise WeatherError("no_such_place")
        found = await provider.forecast(round(where.latitude, 1), round(where.longitude, 1),
                                        PERIODS[period])
        if len(found.days) < PERIODS[period]:
            raise WeatherError("bad_answer")
        return {"summary": _summary(where, found, period), "source": provider.source,
                "result_count": len(found.days), "forecast": _as_json(where, found, period)}
    except WeatherError:
        raise
    except httpx.HTTPError:
        raise WeatherError("unreachable") from None
    except (KeyError, TypeError, ValueError, AttributeError):
        raise WeatherError("bad_answer") from None
