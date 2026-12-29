"""The other half of the one field: the same places without a model, one entry for each book, recording or document."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from app.local.ask import own, tools
from app.local.ask.survey import survey
from app.local.ask.tools.base import Call, Look

_LOOKS = ("search_library", "search_passages", "search_recordings", "search_documents", "search_ideas", "search_conversations")
SNIPPET = 320


async def search(app, query: str, sources: Sequence[str] = (), files: Sequence[str] = ()) -> dict:
    """With files only they are looked in, and what was chosen beside them."""
    known = await survey(app, sources, with_files=bool(files))
    look = Look(app, query, f"search:{query.casefold()}", datetime.now(UTC), only=known.only, files=tuple(files))
    call, groups, usable = Call(tool="search_own", why="search", query=query[:300]), {}, set(known.usable()) if sources or not files else {"search_files"}
    for name in ("search_files", *_LOOKS[1:]):
        if name in usable:
            for p in (await tools.run(call.model_copy(update={"tool": name}), look, limit=5))[0]:
                group = groups.setdefault((p["source"], p["key"]), {"source": p["source"], "kind": p["kind"], "title": p["title"], "about": "", "ref": p["ref"], "hits": []})
                group["hits"].append({"page": p["page"], "section": p["section"], "locator": p["locator"], "text": own.window(p["text"], query, SNIPPET), "ref": p["ref"]})
    if "search_library" in usable and "book_library" not in look.failed:
        groups = await _titles(look, query, groups)
    notices = [s.notice(look.failed[s.id]).as_dict() for s in known.sources if s.id in look.failed]
    notices += [s.notice().as_dict() for s in known.sources if s.id in known.only and not s.usable]
    return {"groups": list(groups.values()), "notices": notices}


async def _titles(look: Look, query: str, groups: dict) -> dict:
    """A book found by its name comes first, even when no passage in it matched. It costs none of the day's text."""
    from app.local.ask import library
    try:
        books = await library.books(look, query, 6)
    except tools.Unavailable as exc:
        look.failed["book_library"] = exc.code
        return groups
    named = {}
    for b in books:
        key = ("book_library", str(b["document_id"]))
        about = ", ".join(filter(None, (", ".join(b["authors"][:3]), str(b["year"] or ""), f"{b['page_count']} pages" if b["page_count"] else "")))
        if key in groups:
            groups[key]["about"] = about
        if b["matched_by"] == "name" and len(named) < 3:
            named[key] = groups.get(key) or {"source": "book_library", "kind": "book", "title": b["title"], "about": about, "ref": {"documentId": b["document_id"]}, "hits": []}
    return {**named, **{k: g for k, g in groups.items() if k not in named}}
