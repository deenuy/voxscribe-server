"""What a citation opens: the place itself, read again from where it is kept. An answer keeps no text of its sources."""
from __future__ import annotations

from datetime import UTC, datetime

from app.local.ask import library, marks, own, web
from app.local.ask.store import AskStore
from app.local.ask.survey import survey
from app.local.ask.tools import (
    ask_library,
    read_apple_reminders,
    read_calendar,
    read_promises,
    read_reminders,
    read_things,
    recall_memory,
)
from app.local.ask.tools.base import Look, Unavailable
from app.local.ask.tools.search_recordings import AROUND_MS
from app.local.context import device_zone, zone

_GONE = "This is not there any more."


async def opened(app, run: dict, n: int) -> dict | None:
    """{text, mark, cut, problem} beside what the source says of itself. None: the answer has no such source."""
    source = next((s for s in run["sources"] if s["n"] == n), None)
    if source is None:
        return None
    look = Look(app, run["question"], run["threadId"], datetime.now(UTC).astimezone(zone(device_zone(app.state.settings))))
    text, mark, cut, problem = "", None, False, None
    if source["kind"] == "book":
        try:
            page = (await library.pages(look, source["ref"]["documentId"], source["page"], source["page"]))["pages"][0]
            text, cut = page["text"], page["text_truncated"]
            mark = marks.find(text, source["ref"].get("mark"))
        except (Unavailable, IndexError) as exc:
            known = next((s for s in (await survey(app)).sources if s.id == source["source"]), None)
            problem = known.notice(getattr(exc, "code", None)).text if known else _GONE
    elif source["kind"] == web.KIND:
        text = web.best(await web.read(source["ref"]["url"]), run["question"], 3)
        text, problem = "\n\n".join(text), None if text else "This page could not be read again here. Open it in your browser."
    elif source["kind"] == web.TOLD:
        text = web.said_in(await AskStore(app.state.store.pool).context(run["threadId"]))
    else:
        text = await _own(look, source)
        problem = None if text else _GONE if source["kind"] not in _LISTS else "This could not be read again now."
    return {**source, "text": text, "mark": {"start": mark[0], "end": mark[1]} if mark else None, "cut": cut, "problem": problem}


# A list is told as it is now: an entry that was added or done since is in it, or gone.
_LISTS = {"library": ask_library, "calendar": read_calendar, "apple_reminders": read_apple_reminders, "todos": read_things, "reminders": read_reminders, "promises": read_promises, "memory": recall_memory}
_READ = {
    "document": ("SELECT text FROM source_chunks WHERE id = %s", "chunkId"),
    "idea": ("SELECT concat_ws(E'\\n', summary, 'Status: ' || status) FROM ideas WHERE id = %s", "ideaId"),
    # Nothing makes or finds a requirements document any more. An answer from before may cite one, and it opens.
    "prd": ("SELECT markdown FROM idea_prds WHERE idea_id = %s", "ideaId"),
    "project_memory": ("SELECT content FROM memory_items WHERE id = %s AND scope = 'project' AND deleted_at IS NULL", "itemId"),
    "project": ("SELECT description FROM projects WHERE id = %s", "projectId"),
    "conversation": ("SELECT string_agg(user_text, E'\\n' ORDER BY turn_n) FROM turns WHERE NOT left_out AND meeting_id = %s", "meetingId"),
}


async def _own(look: Look, source: dict) -> str:
    kind, ref = source["kind"], source["ref"]
    if (tool := _LISTS.get(kind)) is not None:
        try:
            return await tool.again(look, ref)
        except Unavailable:
            return ""
    if kind == "recording" and "startMs" in ref:
        near = await own.rows(look, "SELECT start_ms, speaker, text FROM transcript_segments WHERE meeting_id = %s AND start_ms BETWEEN %s AND %s"
                                    " ORDER BY start_ms, source, id", (ref["meetingId"], ref["startMs"] - AROUND_MS, ref["startMs"] + AROUND_MS))
        return "\n".join(f"[{own.clock(ms)}] {f'{who}: ' if who else ''}{text.strip()}" for ms, who, text in near)
    if kind == "recording":
        sql = ("SELECT overview FROM summaries WHERE meeting_id = %s" if source["section"] == "Summary"
               else "SELECT string_agg(text, E'\\n' ORDER BY offset_ms) FROM notes_blocks WHERE meeting_id = %s")
        key = ref["meetingId"]
    elif kind in _READ:
        sql, key = _READ[kind][0], ref[_READ[kind][1]]
    else:
        return ""
    rows = await own.rows(look, sql, (key,))
    return (rows[0][0] or "")[:20_000] if rows else ""
