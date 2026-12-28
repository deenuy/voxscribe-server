"""Context header injected into the system prompt on every reply turn.

build_context_header(now, cfg) returns a single line such as:
    Today is Saturday 17 October 2026, 8:48 pm, Toronto (America/Toronto). Mode: default. User: Deenu.

The caller passes datetime.now(tz), where tz is device_zone(cfg): the configured zone, else the
machine's own.
Time is read from the OS at the start of each turn, not once per session.
"""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def zone(name: str | None) -> ZoneInfo:
    """The zone a row was set in; UTC for a row written before migration 026 or a bad name."""
    try:
        return ZoneInfo(name) if name else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def device_zone(settings) -> str:
    """The device's time zone, as an IANA name: settings.vox_timezone (VOX_TIMEZONE) when set,
    else the operating system's (the TZ variable, or the zone /etc/localtime points at), else
    UTC. Nothing stores a zone per tenant today; each row keeps the zone it was set in."""
    for name in (getattr(settings, "vox_timezone", "") or "", os.environ.get("TZ", "")):
        name = name.strip().lstrip(":")
        if name and zone(name).key == name:
            return name
    try:
        target = os.path.realpath("/etc/localtime")
    except OSError:
        target = ""
    marker = "zoneinfo/"
    if marker in target:
        name = target.split(marker, 1)[1]
        if zone(name).key == name:
            return name
    return "UTC"


def _local_now(tz_name: str) -> datetime:
    """Return the current local time in the given IANA timezone."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz_name))
    except Exception:
        from datetime import UTC
        return datetime.now(UTC)


def build_context_header(now: datetime, cfg) -> str:
    """Return a single-line context string for the given moment and config.

    Args:
        now: Current datetime (timezone-aware, in the local timezone).
        cfg: Config object with vox_timezone, vox_location, vox_user_name, voice_mode.
    """
    tz_name = device_zone(cfg)
    location = getattr(cfg, "vox_location", "") or ""
    user_name = getattr(cfg, "vox_user_name", "") or ""
    mode = getattr(cfg, "voice_mode", "default") or "default"

    # Format: "Today is Saturday 17 October 2026, 8:48 pm, Toronto (America/Toronto). Mode: default. User: Deenu."
    date_part = now.strftime("%-d %B %Y")           # 17 October 2026
    weekday   = now.strftime("%A")                   # Saturday
    time_part = now.strftime("%-I:%M %p").lower()   # 8:48 pm

    location_clause = ""
    if location:
        location_clause = f", {location} ({tz_name})"
    elif tz_name != "UTC":
        location_clause = f" ({tz_name})"

    parts = [f"Today is {weekday} {date_part}, {time_part}{location_clause}."]
    parts.append(f"Mode: {mode}.")
    if user_name:
        parts.append(f"User: {user_name}.")

    return " ".join(parts)


def build_date_line(now: datetime) -> str:
    """The day and date alone, with no clock time: text that stays the same all day."""
    return f"Today is {now.strftime('%A')} {now.strftime('%-d %B %Y')}."


def current_date_line(cfg) -> str:
    """The date line from the current OS clock in the device's zone."""
    return build_date_line(_local_now(device_zone(cfg)))


def current_context_header(cfg) -> str:
    """Convenience: build the header using the current OS clock in the device's zone."""
    return build_context_header(_local_now(device_zone(cfg)), cfg)
