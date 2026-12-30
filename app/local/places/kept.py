"""What may be written down of an answer from Google Maps (maps.py). By itself, so that every store can use it.

Google lets the ids of places be kept and nothing else. A spoken sentence with places begins with LEAD, so the names can be left out by rule.
"""
from __future__ import annotations

import re

LEAD = "On Google Maps I found "
KEPT = "I found places on Google Maps."
_SAID = re.compile(re.escape(LEAD.strip()) + r"\b.*?(?:\.(?=\s|$)|$)", re.S)


def unsaid(text: str | None) -> str | None:
    """What was said, without what is Google's: for whoever writes it down."""
    return _SAID.sub(KEPT, text) if text and LEAD.strip() in text else text
