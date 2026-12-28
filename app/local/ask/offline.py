"""What the engine does with its pretend models: a deterministic baseline, which keeps tests fast and repeatable.

`terms` and `overlap` are used with real models too, to see whether two searches are the same one and whether a
suggestion is about what was found.

Copied from Bookhound's llm/offline.py (Apache License 2.0, see app/local/ask/__init__.py), without its embeddings:
the engine has its own.
"""
from __future__ import annotations

import re

STOP = set("a an and are as at be by can do does for from how i in is it its of on or that the their this to was what when where which who why with you your between should would".split())


def stem(w: str) -> str:
    for suf in ("ations", "ation", "ing", "ies", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


def terms(text: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[^\W_]+", text.lower()) if w not in STOP and len(w) > 1]


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", re.sub(r"\s+", " ", text)) if len(s.strip()) > 25]


def overlap(claim: str, source: str) -> float:
    c = set(terms(claim))
    return len(c & set(terms(source))) / max(len(c), 1)


def write(question: str, passages: list[str]) -> str:
    """Extractive answer: the best-matching sentence of each of the top passages."""
    q, picked = set(terms(question)), []
    for n, p in enumerate(passages[:6], 1):
        best = max(sentences(p) or [" ".join(p[:200].split())], key=lambda s: len(q & set(terms(s))))
        score = len(q & set(terms(best)))
        if score >= 2 or score == len(q):
            picked.append((score, n, best))
    picked.sort(key=lambda x: (-x[0], x[1]))
    return "\n\n".join(f"{s} [{n}]" for _, n, s in picked[:3])
