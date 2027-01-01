"""The door to the rules for what may leave (ask/outward.py), for the parts that Ask itself is made of and that so cannot import it: the forecast
and the background runs. Nothing is decided here."""
from __future__ import annotations


def place(words: str) -> str:
    """A place that was cut out of a sentence, without a remark that runs on behind it. "" when it cannot be told where it ends."""
    from app.local.ask import outward

    return outward.place(words)


def question(request: str) -> str:
    """What of a request may go to the web: all of it, when nothing stands beside the question."""
    from app.local.ask import outward

    return outward.aloud(request, yes=True) if outward.beside(request) else request


def made(request: str, query: str) -> str:
    """The search words that a model made for it, when each of them may go. Else the question itself, or ""."""
    from app.local.ask import outward

    return outward.made(request, query)
