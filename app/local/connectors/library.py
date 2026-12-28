"""What the engine keeps of the library connector's answers (VOX-TLS-016).

Each function takes the structured answer of one of its tools and returns (JSON text for a model, how
many items). Only the fields named here are kept, each with its type and a bound; the rest, such as a
notice the service adds, is dropped. An answer with another shape raises ValueError.

Kept for a citation: the title, the document's number and the page. Kept for honesty: `matched_by`,
`words_matched`, and `text_truncated`, which is also set when the text was cut here. A search that
finds no passage says that this proves nothing about the books, and where to look next.

Pure: no I/O and no log.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

MAX_LABEL, MAX_LIST, MAX_CHAPTERS = 300, 10, 60
_TEXT_CAPS = (6_000, 3_000, 1_500, 700, 300)

NO_PASSAGE = ("No passage was found. This does not show that no book covers it: a book that has not been "
              "read in full has no passages yet. Look for books on the subject with books.find.")
NO_BOOK = "No book was found for these words. Other words for the same subject may find one."

Shaped = tuple[str, int]


def _kind(value: Any, wanted: type) -> Any:
    if not isinstance(value, wanted) or (wanted is int and isinstance(value, bool)):
        raise ValueError("shape")
    return value


def _label(value: Any) -> str:
    return " ".join(_kind(value, str).split())[:MAX_LABEL]


def _labels(value: Any) -> list[str]:
    return [_label(v) for v in _kind(value, list)[:MAX_LIST]]


def _number(value: Any) -> int | None:
    return None if value is None else _kind(value, int)


def _text(value: Any, cut: Any, cap: int) -> dict[str, Any]:
    text = _kind(value, str)
    return {"text": text[:cap], "text_truncated": _kind(cut, bool) or len(text) > cap}


def _book(row: Mapping) -> dict[str, Any]:
    return {"document_id": _kind(row["document_id"], int), "title": _label(row["title"]),
            "authors": _labels(row["authors"]), "year": _number(row["year"]),
            "doc_type": _label(row["doc_type"]), "page_count": _kind(row["page_count"], int),
            "topics": _labels(row["topics"])}


def _fit(build: Callable[[int], dict], limit: int) -> str:
    """The answer as JSON within `limit`, its texts cut shorter until it fits: never cut JSON."""
    for cap in _TEXT_CAPS:
        whole = json.dumps(build(cap), ensure_ascii=False, separators=(",", ":"))
        if len(whole) <= limit:
            return whole
    raise ValueError("size")


def _shaped(convert: Callable[[Mapping, int], tuple[dict, int]]) -> Callable[[Any, int], Shaped]:
    def shape(answer: Any, limit: int) -> Shaped:
        try:
            count = convert(_kind(answer, Mapping), _TEXT_CAPS[0])[1]
            return _fit(lambda cap: convert(answer, cap)[0], limit), count
        except (KeyError, TypeError, AttributeError):
            raise ValueError("shape") from None
    return shape


@_shaped
def found_books(answer: Mapping, _cap: int) -> tuple[dict, int]:
    rows = [_book(r) | {"matched_by": _label(r["matched_by"])}
            for r in _kind(answer["documents"], list)[:MAX_LIST]]
    out = {"documents": rows, "next_offset": _number(answer["next_offset"])}
    return (out if rows else out | {"note": NO_BOOK}), len(rows)


@_shaped
def found_passages(answer: Mapping, cap: int) -> tuple[dict, int]:
    rows = [{"document_id": _kind(r["document_id"], int), "title": _label(r["title"]),
             "page": _kind(r["page"], int), "section": _label(r["section"]),
             "words_matched": _labels(r["words_matched"])} | _text(r["text"], r["text_truncated"], cap)
            for r in _kind(answer["passages"], list)[:MAX_LIST]]
    out = {"passages": rows, "next_offset": _number(answer["next_offset"])}
    return (out if rows else out | {"note": NO_PASSAGE}), len(rows)


@_shaped
def details(answer: Mapping, cap: int) -> tuple[dict, int]:
    summary = _text(answer["summary"], answer["summary_truncated"], cap)
    return _book(answer) | {
        "summary": summary["text"], "summary_truncated": summary["text_truncated"],
        "chapters": [{"title": _label(c["title"]), "page": _kind(c["page"], int)}
                     for c in _kind(answer["chapters"], list)[:MAX_CHAPTERS]]}, 1


@_shaped
def pages(answer: Mapping, cap: int) -> tuple[dict, int]:
    rows = [{"page": _kind(p["page"], int)} | _text(p["text"], p["text_truncated"], cap)
            for p in _kind(answer["pages"], list)[:3]]
    return {"document_id": _kind(answer["document_id"], int), "title": _label(answer["title"]),
            "page_count": _kind(answer["page_count"], int), "pages": rows}, len(rows)
