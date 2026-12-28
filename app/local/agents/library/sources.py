"""What a model wrote from passages, held to them, with the book and the page named by the engine. Pure.

    cited(text, rows, request=)     (the sentences that stand, the passages they rest on)
    from_text(text, given, ...)     the same for a summary, which has no pages

The model is told to end a sentence with the number of its passage, and to name no book and no page. So a title or a
page in an answer is always one that came back, whether or not the person asked for sources. A sentence is left out when

  - it points to a passage that it was not given
  - it names a page, a figure or a book, or quotes words, that are in nothing it was given and not in the question
  - it points to no passage and shares no telling word with any: that is from the model's own memory

A sentence without a number is given the passage that shares the most words with it.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

from app.local.agents.library.titles import content, found_in, plain
from app.local.reply_chain import split_sentences

SENTENCES = 2               # the sources are the third, and three are spoken (delivery.SPOKEN_SENTENCES)
NO_ANSWER = "NO ANSWER"

_REFS = re.compile(r"\s*[\[(](?:passages?\s*)?(\d+(?:\s*(?:,|and|&)\s*(?:passages?\s*)?\d+)*)[\])]", re.IGNORECASE)
_LATE_REFS = re.compile(r"([.!?])((?:\s*\[(?:passages?\s*)?[\d,\s]+\])+)", re.IGNORECASE)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_QUOTED = re.compile(r"[\"“”*]{1,2}([^\"“”*]{3,}?)[\"“”*]{1,2}|(?<!\w)['‘]([^'‘’]{3,}?)['’](?!\w)")
_RUN = r"((?:[A-Z][\w'’-]*)(?:\s+(?:[A-Z0-9][\w'’-]*|of|the|and|to|in|for|on|with|a))*\s+[A-Z0-9][\w'’-]*)"
_CALLED = re.compile(rf"\b(?i:according to|books?(?: called)?|titled|called|entitled|authors?(?: of)?|written by)\s+(?:the\s+)?{_RUN}|{_RUN},?\s+(?:on\s+)?pages?\s+\d")


def _figure(number: str) -> str:
    whole = number.replace(",", "")
    return whole.rstrip("0").rstrip(".") if "." in whole else whole


def _grounded(sentence: str, given: str) -> bool:
    """Every figure, quotation and named book of the sentence is in what was given."""
    figures = {_figure(n) for n in _NUMBER.findall(given)}
    if any(_figure(n) not in figures for n in _NUMBER.findall(sentence)):
        return False
    words = f" {plain(given)} "
    named = [part for m in (*_QUOTED.finditer(sentence), *_CALLED.finditer(sentence)) for part in m.groups() if part]
    return all(f" {plain(part)} " in words for part in named if plain(part))


def refused(text: str) -> bool:
    """The model said that what it was given does not answer."""
    return re.search(rf"\b{NO_ANSWER}\b", text, re.IGNORECASE) is not None


def cited(text: str, rows: Sequence[dict], *, request: str) -> tuple[list[str], list[dict]]:
    texts = [" ".join([r["title"], r["section"], r["text"]]) for r in rows]
    kept: list[str] = []
    used: list[int] = []
    for sentence in split_sentences(_LATE_REFS.sub(r"\2\1", text)):
        numbers = [int(n) for m in _REFS.finditer(sentence) for n in re.findall(r"\d+", m[1])]
        said = " ".join(_REFS.sub("", sentence).split())
        said = re.sub(r"\s+([.,;:!?])", r"\1", said)
        if any(not 1 <= n <= len(rows) for n in numbers) or not plain(said):
            continue
        given = [texts[n - 1] for n in numbers] or texts
        # The page of a passage is known to the engine and is said by it; a page the model names has to be one of them.
        pages = " ".join(str(rows[n - 1]["page"]) for n in numbers) if numbers else " ".join(str(r["page"]) for r in rows)
        if not _grounded(said, " ".join([*given, pages, request])):
            continue
        if not numbers:
            shared = [len(found_in(content(said), t)) for t in texts]
            if not max(shared):
                continue
            numbers = [shared.index(max(shared)) + 1]
        kept.append(said)
        used += [n - 1 for n in numbers if n - 1 not in used]
        if len(kept) == SENTENCES:
            break
    return kept, [rows[n] for n in used]


def from_text(text: str, given: str, *, request: str) -> list[str]:
    sentences = [" ".join(_REFS.sub("", s).split()) for s in split_sentences(_LATE_REFS.sub(r"\2\1", text))]
    return [s for s in sentences if plain(s) and _grounded(s, f"{given} {request}") and found_in(content(s), given)][:SENTENCES]
