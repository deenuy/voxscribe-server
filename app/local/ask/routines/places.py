"""Whether a find is in the place that a routine asks for, by rule (VOX-GOL-005). Simple on purpose, so that it can be checked by hand:

    1. The instruction names a region of REGIONS (by any of its names): then that region is asked for. It names none: no rule holds,
       and the place is left to what the page and the local model say.
    2. A find whose place is known fits when it names a place of that region, and does not fit when it names only other places.
    3. A find without a place (only "remote", a country, or nothing) fits when it is not remote, or when the instruction allows remote.

A region that is missing is a line more in REGIONS. No model is asked here.
"""
from __future__ import annotations

import re

REGIONS: dict[str, tuple[str, ...]] = {
    "bay area": ("bay area", "san francisco", "sf", "silicon valley", "oakland", "berkeley", "emeryville", "palo alto", "menlo park", "mountain view", "sunnyvale", "santa clara",
                 "san jose", "cupertino", "redwood city", "san mateo", "burlingame", "south san francisco", "san bruno", "foster city", "los altos", "fremont", "milpitas"),
    "new york": ("new york", "nyc", "manhattan", "brooklyn"),
    "los angeles": ("los angeles", "santa monica", "culver city", "pasadena", "el segundo"),
    "seattle": ("seattle", "bellevue", "redmond", "kirkland"),
    "boston": ("boston", "cambridge, ma", "somerville"),
    "austin": ("austin",),
    "toronto": ("toronto", "gta", "mississauga", "markham", "north york"),
    "vancouver": ("vancouver", "burnaby"),
    "montreal": ("montreal", "montréal"),
    "london": ("london",),
    "berlin": ("berlin",),
    "paris": ("paris",),
    "lisbon": ("lisbon", "lisboa"),
}
_NO_PLACE = re.compile(r"\((?:remote possible|remote|hybrid|on site)\)|\b(?:remote|hybrid|on[- ]?site|united states(?: of america)?|usa|u\.s\.a?\.?|us|north america|americas|canada|europe|emea|worldwide|global|anywhere)\b", re.I)
_REMOTE = re.compile(r"\bremote\b", re.I)
_NO_REMOTE = re.compile(r"\b(?:no|not|non|never|without|skip|exclude|excluding|except)\b[^.\n]{0,25}\bremote\b", re.I)


def _names(name: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.I) is not None


def asked(told: str) -> tuple[str, ...]:
    """The names of the places that the instruction asks for. (): it names no region that is known here."""
    return tuple(dict.fromkeys(name for names in REGIONS.values() if any(_names(n, told) for n in names) for name in names))


def remote_allowed(told: str) -> bool:
    return _REMOTE.search(told) is not None and _NO_REMOTE.search(told) is None


def fits(location: str, workplace: str, names: tuple[str, ...], remote_ok: bool) -> bool:
    """`location` and `workplace` as the posting's board states them (boards.py); `names` from `asked`."""
    if not names or any(_names(n, location) for n in names):
        return True
    if re.sub(r"[\s;,|/()-]+", "", _NO_PLACE.sub("", location)):
        return False                    # it names a place, and none that was asked for
    return remote_ok if workplace == "remote" or _REMOTE.search(location) else True
