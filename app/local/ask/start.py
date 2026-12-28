"""What the first page shows: where Ask can look now, and questions that something kept can answer.

No question is invented: each names a recording, a document or an idea that is there and has text.
"""
from __future__ import annotations

from app.local.ask import own, reasons
from app.local.ask.survey import survey
from app.local.ask.tools.base import Look

_LATEST = """
    (SELECT 1 AS n, 'recordings' AS source, m.title FROM meetings m JOIN summaries s ON s.meeting_id = m.id
      WHERE m.origin <> 'wake' AND s.status = 'ready' AND coalesce(s.overview, '') <> '' ORDER BY m.started_at DESC NULLS LAST LIMIT 2)
    UNION ALL
    (SELECT 2, 'documents', name FROM sources WHERE chunk_count > 0 AND status = 'ready' ORDER BY created_at DESC LIMIT 2)
    UNION ALL
    (SELECT 3, 'ideas', title FROM ideas WHERE coalesce(summary, '') <> '' ORDER BY updated_at DESC LIMIT 1)
    ORDER BY 1"""
_ASKS = {"recordings": "What was decided in {}?", "documents": "What are the main points of {}?", "ideas": "What is the idea {} about?"}


async def start(app) -> dict:
    found = await survey(app)
    rows = []
    for s in found.sources:
        why = None if s.usable else s.notice()
        rows.append({"id": s.id, "name": s.name, "own": s.own, "state": "ready" if s.usable else "not_in_ask" if s.state == "ready" else s.state,
                     "reasonCode": why.code if why else None, "reason": why.text if why else None, "configured": reasons.is_set_up(s.code, s.state)})
    asks = [_ASKS[source].format(title.strip()) for _, source, title in await own.rows(Look(app, "", "", None), _LATEST, ()) if 3 <= len(title.strip()) <= 70]
    return {"sources": rows, "questions": asks[:4]}
