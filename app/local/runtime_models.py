"""The models this engine uses, one row for each, as a person reads them.

The status chip asks for one row per role every few seconds (runtime_status.py). This is the same answer of the model
server for somebody who looks: the roles that share a model are together, the name is readable, and the facts the server
gives are there. Nothing is looked up by loading a model, and a fact the server does not give is None.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel

from app.local import runtime_status as rt

Role = Literal["reply", "transcription", "main", "live-assist", "embedding"]
_ORDER: tuple[Role, ...] = ("reply", "transcription", "main", "live-assist", "embedding")


class ModelView(BaseModel):
    id: str                             # as the model server spells it
    name: str                           # made from the id by rule
    roles: list[Role]
    # loaded: in memory now. on_demand: installed, and read into memory with its first use. loading: somebody waits for
    # it, or its server is being started. unavailable: not installed. error: it cannot be used; reasonCode says why.
    state: Literal["loaded", "loading", "on_demand", "unavailable", "error"]
    reasonCode: Literal["not_installed", "runtime_down", "speech_missing"] | None = None
    memoryBytes: int | None = None      # in use now, as its server says; null when it is not loaded or nobody measures it
    fileBytes: int | None = None        # on disk, which is not what it takes in memory
    parameters: str | None = None
    quantization: str | None = None
    contextTokens: int | None = None    # the window it is loaded with
    contextMostTokens: int | None = None  # the longest it can have


# ── a name that reads well ───────────────────────────────────────────────────

_SIZE = re.compile(r"[a-z]?\d+(?:\.\d+)?[bm]", re.I)                # 12b, e4b, 1.7b, 137m
_QUANT = re.compile(r"(?:i?q\d\w*|b?f\d{2}|fp\d{2}|int\d+|gguf|mlx|awq|gptq)", re.I)
_GLUED = re.compile(r"([a-z]{2,})(\d[\d.]*)", re.I)                 # gemma4, llama3.2


def _word(word: str) -> str:
    if _SIZE.fullmatch(word):
        return word.upper()
    if glued := _GLUED.fullmatch(word):
        return f"{_word(glued[1])} {glued[2]}"
    letters = word.isalpha() and word.islower()
    if letters and len(word) <= 3 and not re.search("[aeiouy]", word):
        return word.upper()                                         # an abbreviation: gpt, bge
    return word[:1].upper() + word[1:] if word[:1].islower() else word


def _words(text: str) -> str:
    return " ".join(_word(w) for w in re.split(r"[-_\s]+", text) if w and not _QUANT.fullmatch(w))


def readable(identifier: str) -> str:
    """"gemma4:12b" is "Gemma 4 · 12B". Where it was fetched from, how it is packed and "latest" say nothing about which
    model it is and are left out. The rule knows no product, so a new model reads well too."""
    family, _, tag = identifier.strip().rstrip("/").rpartition("/")[2].partition(":")
    tag = re.sub(r"(?i)[-_]?(?:i?q\d\w*|b?f16|fp\d{2})$", "", tag)
    parts = [_words(family), "" if tag == "latest" else _words(tag)]
    return " · ".join(p for p in parts if p) or identifier


def _speech_name(model: str) -> str:
    """The speech model is named by its size alone in the settings ("small.en"), or by where it is fetched from."""
    name = readable(re.sub(r"(?i)^(?:faster-)?whisper-", "", model.rstrip("/").rpartition("/")[2]))
    return f"Whisper {name}"


# ── the rows ─────────────────────────────────────────────────────────────────


def _known(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) and value.strip().lower() != "unknown" else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _entry(tag: str, entries: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    by_name = {e.get("name") or e.get("model") or "": e for e in entries}
    spelled = rt._match(tag, list(by_name))
    return by_name[spelled] if spelled else None


def _served(tag: str, roles: list[Role], probe: dict | None, *, starting: bool, waited_for: set[str]) -> ModelView:
    if probe is None:
        return ModelView(id=tag, name=readable(tag), roles=roles, state="loading" if starting else "error",
                         reasonCode=None if starting else "runtime_down")
    loaded, installed = _entry(tag, probe["loaded"]), _entry(tag, probe["installed"])
    found = loaded or installed
    if found is None:
        return ModelView(id=tag, name=readable(tag), roles=roles, state="unavailable", reasonCode="not_installed")
    known = {**((installed or {}).get("details") or {}), **{k: v for k, v in ((loaded or {}).get("details") or {}).items() if v}}
    name = found.get("name") or tag
    wanted = any(rt._match(asked, [name]) for asked in waited_for)
    return ModelView(
        id=name, name=readable(name), roles=roles, state="loaded" if loaded else "loading" if wanted else "on_demand",
        memoryBytes=_count((loaded or {}).get("size")), fileBytes=_count((installed or {}).get("size")),
        parameters=_known(known.get("parameter_size")), quantization=_known(known.get("quantization_level")),
        contextTokens=_count((loaded or {}).get("context_length")), contextMostTokens=_count(known.get("context_length")))


def _speech(settings, provider: Any, usable: bool) -> ModelView:
    """Speech recognition runs in the engine itself, so no server says what it takes in memory."""
    in_memory = getattr(provider, "loaded", False)
    return ModelView(
        id=f"faster-whisper:{settings.asr_model}", name=_speech_name(settings.asr_model), roles=["transcription"],
        state="error" if not usable else "loaded" if in_memory else "on_demand",
        reasonCode=None if usable else "speech_missing", quantization=_known(getattr(provider, "compute_type", None)))


def rows(*, settings, probe: dict | None, speech: Any, speech_usable: bool, starting: bool = False,
         waited_for: set[str] = frozenset()) -> list[ModelView]:
    """One row for each model. `speech` is the engine's speech provider, `waited_for` the models of the calls that have
    no word yet (app/local/usage/meter.py)."""
    if settings.providers == "fake":
        return [ModelView(id="fake:deterministic", name=readable("fake:deterministic"), roles=list(_ORDER), state="loaded")]
    installed = [m.get("name") or "" for m in (probe or {}).get("installed", [])]
    roles: dict[str, list[Role]] = {}
    for role, tag in rt.configured_models(settings):
        # Two spellings of one model ("x" and "x:latest") are one model.
        name = rt._match(tag, installed) or (tag if ":" in tag else f"{tag}:latest")
        roles.setdefault(name, []).append(role)
    found = [_served(tag, sorted(held, key=_ORDER.index), probe, starting=starting, waited_for=waited_for) for tag, held in roles.items()]
    return sorted([*found, _speech(settings, speech, speech_usable)], key=lambda m: _ORDER.index(m.roles[0]))
