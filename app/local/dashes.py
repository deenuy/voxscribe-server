"""No long dash in anything that Vox writes or says (VOX-PSN-010): a comma, a full stop or "to" stands there. Plain code on every way out, for
a model puts one now and then whatever it is told. An address, code and a normal hyphen stay as they are."""
from __future__ import annotations

import re

LONG = "—–"
TOLD = "Never write a long dash, neither the em dash nor the en dash: write a comma, a full stop or \"to\"."
_KEEP = re.compile(r"(https?://\S+|```.*?```|`[^`\n]*`)", re.S)
_RANGE = re.compile(rf"(?<=[\d%KkMm])\s?[{LONG}]\s?(?=[$€£]?\d)|(?<=[AaPp][Mm])\s?[{LONG}]\s?(?=\d)")
_START = re.compile(rf"^(\s*)[{LONG}]\s+", re.M)
_WORD = re.compile(r"(?<=\w)[–](?=\w)")


def plain(text: str) -> str:
    if not text or not any(c in text for c in LONG):
        return text

    def one(part: str) -> str:
        part = _START.sub(r"\1- ", _RANGE.sub(" to ", part))
        part = _WORD.sub("-", part)
        part = re.sub(rf"\s*[{LONG}]\s*(?=[.,;:!?)]|$)", "", part)
        return re.sub(rf"(?:\s*[,;:])?\s*[{LONG}]\s*", ", ", part)
    return "".join(x if n % 2 else one(x) for n, x in enumerate(_KEEP.split(text)))


def in_blocks(value):
    """The same for the words of an answer's blocks. Names, addresses and titles that are somebody else's stay."""
    if isinstance(value, dict):
        return {k: plain(v) if k in ("text", "intro", "closing", "note") and isinstance(v, str) else in_blocks(v) if isinstance(v, (dict, list)) else v for k, v in value.items()}
    return [in_blocks(x) for x in value] if isinstance(value, list) else value
