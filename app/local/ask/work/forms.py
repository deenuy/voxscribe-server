"""The forms that a model fills in, as JSON schemas in few words."""
from __future__ import annotations


def text(most: int = 400) -> dict:
    return {"type": "string", "maxLength": most}


def number(low: float | None = None, high: float | None = None, *, whole: bool = False) -> dict:
    return {"type": "integer" if whole else "number"} | ({} if low is None else {"minimum": low}) | ({} if high is None else {"maximum": high})


def one_of(*words: str) -> dict:
    return {"type": "string", "enum": list(words)}


def many(item: dict, low: int, high: int) -> dict:
    return {"type": "array", "items": item, "minItems": low, "maxItems": high}


def form(**fields: dict) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def refs(sources: int, low: int = 1, high: int = 3) -> dict:
    """Numbers of sources, and no other number than those there are."""
    return many({"type": "integer", "minimum": 1, "maximum": max(1, sources)}, low, high)
