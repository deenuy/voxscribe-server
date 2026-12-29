"""The pretend library of the invented town, with authors, chapters and summaries. Like the real one, it always finds
something near in meaning, also for a word that no book has."""
from __future__ import annotations

from app.local.ask import offline
from evals.ask.corpus import BOOKS

CUT = 330
_ABOUT = {
    "Keeping the Orran Light": (["Ada Harbour"], 1999, ["lighthouses"], "How the light above the bay was lit, kept and at last made automatic."),
    "Tides and Moorings": (["Bo Mist", "Ada Harbour"], 2008, ["boats", "tides"], ""),
    "The Herring Years": (["Bo Mist"], 2015, ["fishing", "history"], "The rise and the end of the herring trade in one small town."),
    "Building the Clinker Boat": (["Cy Larch"], 2003, ["boatbuilding"], "A first boat of larch and oak, step by step."),
}
CHAPTERS = {
    "Keeping the Orran Light": ["The first lamp", "Whale oil", "Rapeseed oil", "The fog bell", "The clockwork striker", "Hard winters", "Eleven keepers", "Mira Tolland", "The weather book", "Two flashes",
                                "The turning gear", "Mercury", "The automatic light"],
    "Tides and Moorings": ["The tide", "Four lines", "Knots and rope", "The buoys"],
    "The Herring Years": ["The height of it", "The fish leave", "After the herring", "The drifters"],
    "Building the Clinker Boat": [],
}
_NUMBER = {title: n for n, title in enumerate(BOOKS, 1)}


def _document(title: str, matched: str = "") -> dict:
    authors, year, topics, _ = _ABOUT[title]
    return {"document_id": _NUMBER[title], "title": title, "authors": authors, "year": year, "doc_type": "book", "page_count": len(BOOKS[title]), "topics": topics} | ({"matched_by": matched} if matched else {})


def look_up(name: str, args: dict):
    if name == "bookhound_find_documents":
        rows = sorted(BOOKS, key=lambda t: -offline.overlap(args["query"], f"{t} {' '.join(_ABOUT[t][0])}"))
        rows = [_document(t, "name" if offline.overlap(args["query"], f"{t} {' '.join(_ABOUT[t][0])}") else "subject") for t in rows]
        first = args.get("offset", 0)
        return {"documents": rows[first:first + args["limit"]], "next_offset": None}
    if name == "bookhound_search_passages":
        rows = sorted(((offline.overlap(args["query"], f"{t} {x}"), t, p, x) for t, ps in BOOKS.items() for p, x in ps.items()), key=lambda r: (-r[0], r[1], r[2]))
        first = args.get("offset", 0)
        end = first + args["limit"]
        return {"next_offset": end if end < len(rows) else None, "passages": [
            {"document_id": _NUMBER[t], "title": t, "page": p, "section": "", "text": x[:CUT], "text_truncated": len(x) > CUT, "words_matched": []} for _, t, p, x in rows[first:end]]}
    title = next((t for t, n in _NUMBER.items() if n == args["document_id"]), None)
    if title is None:
        return "No document with that number is open to this connector"
    if name == "bookhound_get_document":
        return _document(title) | {"summary": _ABOUT[title][3], "summary_truncated": False, "chapters": [{"title": c, "page": 3 + 11 * n} for n, c in enumerate(CHAPTERS[title])]}
    if args["start_page"] > len(BOOKS[title]):
        return f"This document has {len(BOOKS[title])} pages"
    return {"document_id": args["document_id"], "title": title, "page_count": len(BOOKS[title]),
            "pages": [{"page": p, "text": BOOKS[title][p], "text_truncated": False} for p in range(args["start_page"], args["end_page"] + 1) if p in BOOKS[title]]}
