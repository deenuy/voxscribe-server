"""The weather from Google Maps, for now, today and tomorrow (docs/tools/google_maps.md). Asked before the other source, which answers for a
week, without a key, over the limit, and whenever Google does not.

    report(app, place, when)    the same result as weather.forecast gives (tools/builtin.py), or None. `place` None: at their home address
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import timedelta

from app.local import assembled
from app.local.counting import form
from app.local.places import kept
from app.local.places.saved import home
from app.local.places.service import on
from app.local.tools import google_maps
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext, ToolFailed, ToolOutcome, ToolResult

log = logging.getLogger("app.local.places")

KEPT = "I looked up the weather on Google Maps."


def _degrees(value: object) -> int:
    return round(float(value["degrees"]))


def _sky(w: Mapping) -> str:
    return str(w["weatherCondition"]["description"]["text"]).lower()[:40]


async def report(app, place: str | None, when: str, ctx: CallContext) -> ToolOutcome | None:
    if when not in ("today", "tomorrow") or not on(app):
        return None
    try:
        if await google_maps.state(app) is not None:
            return None
        lives = await home(app) if place is None else None
        if place is None and lives is None:
            return None
        where = lives.waypoint() if lives is not None else {"address": place}
        name = place or await assembled.place_of(app) or "your area"
        day = assembled.now_of(app).date() + timedelta(days=when == "tomorrow")

        async def look(_args: dict) -> ToolResult:
            async def one(**more) -> Mapping:
                found = await google_maps.ask(app, {"location": where, "capabilities": ["WEATHER"], "languageCode": "en",
                                                    "weatherOptions": {"unitsSystem": "METRIC"}, **more}, tool="lookup_weather")
                return found["weather"]
            try:
                ahead = await one(date={"year": day.year, "month": day.month, "day": day.day})
                now = await one() if when == "today" else None
                high, low = _degrees(ahead["maxTemperature"]), _degrees(ahead["minTemperature"])
                wet = ((ahead.get("precipitation") or {}).get("probability") or {}).get("percent")
                line = f"{_sky(ahead)}, high {high}, low {low}" + (f", {round(wet)}% chance of rain or snow" if wet else "") + "."
                shown = {"place": name, "days": [{"day": day.isoformat(), "sky": _sky(ahead), "high": high, "low": low, "wet": round(wet) if wet is not None else None}]}
                if now is None:
                    said = [f"Tomorrow in {name}: {line}"]
                else:
                    warm, sky = _degrees(now["temperature"]), _sky(now)
                    said, shown = [f"It's {warm} {form(warm, 'degree')} in {name} now, {sky}.", f"Today: {line}"], shown | {"now": warm, "sky": sky}
            except google_maps.MapsFailed as exc:
                raise ToolFailed(exc.code) from None
            except (KeyError, TypeError, ValueError):
                raise ToolFailed("bad_answer") from None
            for n, sentence in enumerate(said):
                kept.mark(sentence, "" if n else KEPT)
            return ToolResult(fields={"summary": " ".join(said), "source": "Google Maps", "result_count": 1, "forecast": json.dumps(shown, ensure_ascii=False)})
        out = await tool_runtime.call(app, google_maps.MAPS_WEATHER, {"period": when}, ctx, look)
        log.info("maps: weather status=%s code=%s", out.status, out.error_code)
        return out if out.executed else None
    except Exception as exc:  # noqa: BLE001 - the other source is there
        log.warning("maps: the weather was not told error=%s", type(exc).__name__)
        return None
