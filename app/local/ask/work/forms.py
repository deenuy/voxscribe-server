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


def tidy(shape: dict, value):
    """A text that was cut off where the form ended loses its last, half sentence. The model server stops in the middle of a word."""
    if shape["type"] == "object":
        return {k: tidy(v, value[k]) for k, v in shape["properties"].items()}
    if shape["type"] == "array":
        return [tidy(shape["items"], v) for v in value]
    if not isinstance(value, str) or "maxLength" not in shape or len(value) < shape["maxLength"] - 1 or value.rstrip()[-1:] in ".!?":
        return value
    whole = max(value.rfind(x) for x in (". ", "! ", "? "))
    return value[:whole + 1] if whole > 0 else value.rsplit(" ", 1)[0].rstrip(" ,;:")


def fault(shape: dict, value, at: str = "the form") -> str | None:
    """What is wrong with a filled-in form, in words that a model can use; None when it fits. The model server holds a model to the form, and not every
    build of a model can be held: this makes sure. A text that is too long is no fault."""
    kind = shape["type"]
    if "enum" in shape:
        return None if value in shape["enum"] else f"{at} has to be one of {', '.join(map(str, shape['enum'][:12]))}"
    if kind == "object":
        if not isinstance(value, dict):
            return f"{at} is no object"
        if missing := [k for k in shape["required"] if k not in value]:
            return f"{at} lacks {', '.join(missing)}"
        return next((f for k, v in shape["properties"].items() if (f := fault(v, value[k], k))), None)
    if kind == "array":
        if not isinstance(value, list):
            return f"{at} is no list"
        if not shape["minItems"] <= len(value) <= shape["maxItems"]:
            return f"{at} has {len(value)} entries and needs {shape['minItems']} to {shape['maxItems']}"
        return next((f for v in value if (f := fault(shape["items"], v, f"an entry of {at}"))), None)
    if kind in ("integer", "number"):
        if isinstance(value, bool) or not isinstance(value, int | float) or kind == "integer" and int(value) != value:
            return f"{at} is no {'whole ' if kind == 'integer' else ''}number"
        return None if shape.get("minimum", value) <= value <= shape.get("maximum", value) else f"{at} lies outside {shape.get('minimum')} to {shape.get('maximum')}"
    return None if isinstance(value, str) else f"{at} is no text"
